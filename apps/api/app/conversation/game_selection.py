"""Select games before aggregating measures. An empty selection is never the full season."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Literal, get_args

from app.conversation.measure_calculation import Population, calculate, final_games, measured_value
from app.conversation.measure_request import COUNTS, SHOTS, Measure, MeasureSet, mode_for
from app.conversation.team_selection import team_selection
from app.models.box_score import PlayerGameStat, TeamGameStat
from app.services.analyst_player_stats import observed_appearances
from app.services.analyst_provenance import team_stat_projection
from app.services.analyst_team_splits import capture_row_evidence, threshold_count
from app.services.analyst_tools import AnalystTools
from app.services.evidence_contracts import VerifiedClaim
from app.services.query_comparison_windows import WINDOW_COUNT, window_count
from app.services.query_operation_decisions import UNSUPPORTED_CUTOFF
from app.services.query_operations import _COMPARATOR_WORDS, ThresholdSpec, threshold_text
from app.services.query_resolution import ResolvedQuery
from app.services.season_scope import PlayoffRound, explicit_phase, round_dates, round_label
from pydantic import BaseModel
from sqlalchemy import select


@dataclass(frozen=True)
class Selection:
    scope: ResolvedQuery
    spec: MeasureSet
    claims: list[VerifiedClaim]
    memory: dict[str, Any]


_COMPARISON = r"\b(" + "|".join(_COMPARATOR_WORDS) + r") "
_LIMIT_UNIT = (
    r"offensive rebounds?|defensive rebounds?|rebounds?|assists?|blocks?|steals?|"
    r"turnovers?|points?|pts|minutes?|threes|three pointers?|three|free throws?|the line|"
    r"field goals?"
)
_LIMIT = re.compile(
    rf"{_COMPARISON}(\d+|{WINDOW_COUNT}) (?:made )?(?:(percent|pct)(?: from)? )?"
    rf"({_LIMIT_UNIT})\b"
)
_BEST = re.compile(r"\b(?:best|highest|most|peak|lowest|worst|fewest)\b")
_ROUNDS = re.compile(r"\b(?:each|every|by|per) (?:playoff )?round\b")
_REFER = re.compile(r"\b(?:those|these|them|that game|that month|that based on|same games?)\b")


class Constraint(BaseModel, frozen=True):
    metric: str
    cutoff: ThresholdSpec
    percent: bool

    def describe(self) -> str:
        label = self.metric.replace("_", " ")
        if self.metric in SHOTS:
            label = ("on " if self.percent else "made ") + SHOTS[self.metric][1]
        if not self.percent and self.cutoff.value == 1:
            label = label.removesuffix("s")
        return self.cutoff.describe(f"% {label}" if self.percent else label).replace(" %", "%")

    def matches(self, row: PlayerGameStat | TeamGameStat) -> bool:
        denominator = getattr(row, self.metric + "_attempted") if self.percent else 1
        if not denominator:
            return False
        key = self.metric + "_made" if self.metric in SHOTS else self.metric
        value = getattr(row, key)
        return self.cutoff.accepts(100 * value / denominator if self.percent else value)


def _constraint(match: re.Match[str]) -> Constraint | None:
    comparator, value, pct, term = match.groups()
    cutoff = ThresholdSpec(
        subject="own_points", comparator=_COMPARATOR_WORDS[comparator], value=window_count(value)
    )
    for key, (pattern, _) in SHOTS.items():
        if (
            re.fullmatch(pattern, term)
            or term == "three"
            and key == "three_pointers"
            or term == "the line"
            and key == "free_throws"
        ):
            return Constraint(metric=key, cutoff=cutoff, percent=bool(pct))
    if not pct:
        for key, pattern in COUNTS.items():
            if re.fullmatch(pattern, term):
                return Constraint(metric=key, cutoff=cutoff, percent=False)
    return None


def conditions(q: str) -> tuple[str, tuple[Constraint, ...]] | None:
    """Remove only checked predicates; the remaining words name the requested measure."""
    q = re.sub(
        rf"\b((?:scores?|scored|scoring|put up) {_COMPARISON}\d+)"
        r"(?=$| (?:in|this|last|at|on|and)\b)",
        r"\1 points",
        q,
    )
    limits = list(_LIMIT.finditer(q))
    if not limits:
        return None if re.search(rf"{_COMPARISON}\d+\b(?! games?\b)", q) else (q, ())
    rest = _LIMIT.sub(" ", q)
    if (
        re.search(r"\b(?:or|attempted|opponents?|held|hold|not)\b", rest)
        or re.search(rf"{_COMPARISON}(?:\d+|{WINDOW_COUNT})\b", rest)
        or re.search(rf"\b\d+ (?:{_LIMIT_UNIT})\b", rest)
    ):
        return None
    parsed = tuple(c for m in limits if (c := _constraint(m)))
    return (rest, parsed) if len(parsed) == len(limits) else None


async def _thresholds(
    tools: AnalystTools, base: ResolvedQuery, limits: tuple[Constraint, ...], memory: dict[str, Any]
) -> Selection | None:
    games = {g.id: g for g in tools.selected_games(base) if g.status == "final"}
    rows: list[PlayerGameStat | TeamGameStat]
    if base.player_ids:
        pid = base.player_ids[0]
        observed, _, _ = observed_appearances(tools, pid, games, base)
        if not observed:
            return None
        rows = [stat for stat, _ in observed]
        name, subject = observed[0][1].full_name, f"player:{pid}"
        evidence = [tools.receipt(games[s.game_id], s, player) for s, player in observed]
    else:
        if any(c.metric == "minutes" for c in limits):
            return None
        rows = list(
            await tools.db.scalars(
                select(TeamGameStat).where(
                    TeamGameStat.release_id == tools.release.id,
                    TeamGameStat.team_id == "NYK",
                    TeamGameStat.game_id.in_(games),
                )
            )
        )
        if not rows or len(rows) != len(games):
            return None
        name, subject = "Knicks", "team:NYK"
        evidence = [
            capture_row_evidence(
                tools,
                games[s.game_id],
                s,
                collection="team_game_stats",
                canonical_id=f"team:{games[s.game_id].nba_game_id}:NYK",
                project=team_stat_projection,
            )
            for s in rows
        ]
    pool = {s.game_id for s in rows}
    if memory:
        pool.intersection_update(memory["ids"])
    matching = sorted(
        s.game_id for s in rows if s.game_id in pool and all(c.matches(s) for c in limits)
    )
    details = " and ".join(c.describe() for c in limits)
    unit = "appearances" if base.player_ids else "games"
    text = (
        f"{name}: {len(matching)} of {len(pool)} {'qualifying ' if memory else ''}{unit} "
        f"with {details} ({tools.release.season})."
    )
    claim = tools.claim(
        subject=subject,
        metric="qualifying_games",
        value=len(matching),
        unit=unit,
        games=[games[i] for i in sorted(pool)],
        evidence=evidence,
        statement=text,
        scope=base,
        sample=len(pool),
        denominator=len(pool),
        eligibility={"qualifying_game_ids": matching, "condition": details},
    )
    return Selection(
        base,
        MeasureSet(measures=()),
        [claim],
        {"kind": "filter", "ids": matching, "pool": sorted(pool)},
    )


def window_followup(
    q: str,
    scope: ResolvedQuery,
    prior: ResolvedQuery,
    named: tuple[Measure, ...],
    old: MeasureSet,
) -> tuple[ResolvedQuery, tuple[Measure, ...]]:
    match = re.search(rf"\b(first|last|final) ({WINDOW_COUNT})\b", q)
    if not match or not old.measures or not re.search(r"\b(?:both|each|same|that number)\b", q):
        return scope, named
    scope = scope.model_copy(
        update={
            "relative_game_position": "first" if match[1] == "first" else "last",
            "relative_game_count": window_count(match[2]),
            "season_type": explicit_phase(q) or prior.season_type,
            "game_ids": [],
        }
    )
    return scope, tuple(dict.fromkeys((*old.measures, *named)))


def monthly_request(q: str) -> bool:
    return bool(re.search(r"\b(?:by month|each month|monthly|month by month)\b", q))


def _buckets(tools: AnalystTools, base: ResolvedQuery, unit: str) -> dict[str, list[int]]:
    buckets: dict[str, list[int]] = defaultdict(list)
    for game in final_games(tools, base):
        buckets[game.game_date.isoformat()[: 7 if unit == "month" else 10]].append(game.id)
    return buckets


async def monthly_selection(
    tools: AnalystTools, base: ResolvedQuery, named: tuple[Measure, ...]
) -> Selection | None:
    if (
        not named
        or len(base.player_ids) > 1
        or len(base.team_ids) > 1
        or re.search(
            r"\b(?:per[- ]?36|when|without|off the bench|starts?|as a reserve|in wins and losses|"
            r"home and away|highest|lowest|most|fewest|best|worst)\b",
            tools.question,
            re.I,
        )
        or base.relative_game_count
        or base.periods
        or base.threshold
        or base.operation_reason
        or base.player_ids
        and any(m.key in {"record", "points_allowed", "margin"} for m in named)
        or not base.player_ids
        and any(m.key in {"minutes", "plus_minus"} for m in named)
    ):
        return None
    buckets = _buckets(tools, base, "month")
    if not buckets:
        return None
    groups = [Population(label, base, frozenset(ids)) for label, ids in buckets.items()]
    spec = MeasureSet(measures=named)
    claims = await calculate(tools, spec, groups, base.player_ids)
    return Selection(base, spec, claims, {"kind": "month", "groups": buckets})


async def select_games(
    tools: AnalystTools,
    q: str,
    base: ResolvedQuery,
    prior: ResolvedQuery | None,
    named: tuple[Measure, ...],
    old: MeasureSet,
    memory: dict[str, Any],
) -> Selection | None:
    if len(base.player_ids) > 1 or base.comparison or base.periods:
        return None
    if tools.scope and tools.scope.operation_reason not in {None, UNSUPPORTED_CUTOFF}:
        return None
    q = threshold_text(tools.question)
    if tools.scope and tools.scope.operation_reason and not _LIMIT.search(q):
        return None
    if not base.player_ids and (team := await team_selection(tools, q, base, prior, named, memory)):
        return Selection(*team)
    if prior and _REFER.search(q) and memory and explicit_phase(q) in {None, prior.season_type}:
        base = prior
    else:
        memory = {}
    kind = memory.get("kind")
    if (
        prior
        and prior.operation == "score_threshold"
        and prior.threshold
        and _REFER.search(q)
        and not explicit_phase(q)
    ):
        games = tools.considered_games(prior)
        match = threshold_count(tools, prior, games)
        if match.claims:
            memory = {"ids": match.claims[0].game_ids, "pool": [g.id for g in games]}
            kind, base = "filter", prior
    if (
        base.opponent_id
        and not base.player_ids
        and re.search(r"\bboth (?:sides|teams)\b", q)
        and any(m.key == "points" for m in named)
    ):
        points = next(m for m in named if m.key == "points")
        allowed = points.model_copy(update={"key": "points_allowed"})
        spec = MeasureSet(measures=tuple(dict.fromkeys((*named, allowed))))
        return Selection(base, spec, await calculate(tools, spec, [Population("", base)], []), {})
    if (
        re.search(r"\b(?:how many|how often|count)\b", q)
        and "allowed" not in q
        and (parsed := conditions(q))
        and (limits := parsed[1])
        and (kind == "filter" or len(limits) > 1 or any(c.metric != "points" for c in limits))
    ):
        return await _thresholds(tools, base, limits, memory if kind == "filter" else {})
    if kind == "filter" and re.search(r"\b(?:record|won|wins?|losses)\b", q):
        spec = MeasureSet(
            measures=(
                Measure(key="record", mode="total"),
                Measure(key="win_percentage", mode="percentage"),
            )
        )
        selected = frozenset(memory["ids"] or ())
        team = base.model_copy(update={"player_ids": [], "operation": None})
        groups = [Population("in qualifying games", team, selected)]
        if re.search(r"\b(?:other|rest|remaining|nonqualifying)\b", q):
            groups.append(
                Population("in the remaining games", team, frozenset(memory["pool"]) - selected)
            )
        return Selection(base, spec, await calculate(tools, spec, groups, []), memory)
    if kind in {"game", "month"} and (named or old.measures):
        spec = MeasureSet(measures=named if any(m.key != "games" for m in named) else old.measures)
        groups = [
            Population(label, base, frozenset(ids)) for label, ids in memory["groups"].items()
        ]
        if re.search(r"\b(?:full|whole|entire|overall)\b", q):
            groups.append(Population("overall", base))
        return Selection(base, spec, await calculate(tools, spec, groups, base.player_ids), memory)
    if _ROUNDS.search(q) and (named or old.measures):
        spec = MeasureSet(
            measures=old.measures
            if old.measures and not any(m.key != "games" for m in named)
            else named
        )
        base = base.model_copy(update={"season_type": "playoffs", "game_ids": []})
        groups = []
        for stage in get_args(PlayoffRound):
            if interval := round_dates(stage, tools.games, base.date_start, base.date_end):
                groups.append(
                    Population(
                        round_label(stage),
                        base.model_copy(
                            update={"date_start": interval[0], "date_end": interval[1]}
                        ),
                    )
                )
        if not groups:
            return None
        if re.search(r"\b(?:whole|full|overall)\b", q):
            groups.append(Population("overall", base))
        return Selection(base, spec, await calculate(tools, spec, groups, base.player_ids), {})
    if (
        not _BEST.search(q)
        or len(named) != 1
        or named[0].key not in COUNTS
        or named[0].key in {"games", "record", "win_percentage", "loss_percentage"}
    ):
        return None
    unit: Literal["game", "month"]
    if re.search(r"\bmonth\b", q):
        unit = "month"
    elif base.player_ids and re.search(r"\bgame\b", q):
        unit = "game"
    else:
        return None
    metric = named[0].key
    spec = MeasureSet(measures=(Measure(key=metric, mode=mode_for(q) or "total"),))
    buckets = _buckets(tools, base, unit)
    groups = [Population(label, base, frozenset(ids)) for label, ids in buckets.items()]
    claims = await calculate(tools, spec, groups, base.player_ids)
    scored = []
    for claim, group in zip(claims, groups, strict=True):
        value = measured_value(claim, spec.measures[0])
        if value is None:
            if (
                base.player_ids
                and not claim.sample_size
                and not claim.eligibility.get("missing_box_scores")
            ):
                # A verified DNP isn't an eligible game or an unknown score.
                continue
            text = f"There isn't enough data to rank those {unit}s. {claim.statement}"
            return Selection(base, spec, [claim.model_copy(update={"statement": text})], {})
        scored.append((value, claim, group.label))
    if not scored:
        return None
    best = (min if re.search(r"\b(?:lowest|worst|fewest)\b", q) else max)(v for v, _, _ in scored)
    winners = {label: buckets[label] for v, c, label in scored if v == best}
    return Selection(
        base, spec, [c for v, c, label in scored if v == best], {"kind": unit, "groups": winners}
    )
