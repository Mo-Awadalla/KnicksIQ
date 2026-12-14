"""Select games before aggregating measures. An empty selection is never the full season."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Literal, get_args

from app.conversation.measure_calculation import Population, calculate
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
from app.services.query_operations import normalize_text
from app.services.query_resolution import ResolvedQuery
from app.services.season_scope import PlayoffRound, explicit_phase, round_dates, round_label
from sqlalchemy import select


@dataclass(frozen=True)
class Selection:
    scope: ResolvedQuery
    spec: MeasureSet
    claims: list[VerifiedClaim]
    memory: dict[str, Any]


_LIMIT = re.compile(
    rf"\b(at least|at most|more than|fewer than|under|over) (\d+|{WINDOW_COUNT}) "
    r"(?:(?:made|attempted) )?(?:(percent|pct)(?: from)? )?"
    r"(offensive rebounds?|defensive rebounds?|rebounds?|assists?|blocks?|steals?|"
    r"turnovers?|points?|threes|three pointers?|three|free throws?|the line|field goals?)\b"
)
_BEFORE = re.compile(
    rf"\b(?:previous|preceding) ({WINDOW_COUNT}) (?:games?|appearances?)\b|"
    rf"\b({WINDOW_COUNT}) (?:games?|appearances?) (?:right |immediately )?"
    r"before (?:that|those|them)\b"
)
_BEST = re.compile(r"\b(?:best|highest|most|peak|lowest|worst|fewest)\b")
_ROUNDS = re.compile(r"\b(?:each|every|by|per) (?:playoff )?round\b")
_REFER = re.compile(r"\b(?:those|these|them|that game|that month|that based on|same games?)\b")


@dataclass(frozen=True)
class Constraint:
    metric: str
    comparison: str
    value: int
    percent: bool

    def describe(self) -> str:
        label = self.metric.replace("_", " ")
        if self.metric in SHOTS:
            label = ("on " if self.percent else "made ") + SHOTS[self.metric][1]
        if not self.percent and self.value == 1:
            label = label.removesuffix("s")
        return f"{self.comparison} {self.value}{'%' if self.percent else ''} {label}"

    def matches(self, row: PlayerGameStat | TeamGameStat) -> bool:
        denominator = getattr(row, self.metric + "_attempted") if self.percent else 1
        if not denominator:
            return False
        key = self.metric + "_made" if self.metric in SHOTS else self.metric
        left = getattr(row, key) * (100 if self.percent else 1)
        right = self.value * denominator
        match self.comparison:
            case "at least":
                return left >= right
            case "at most":
                return left <= right
            case "more than" | "over":
                return left > right
            case _:
                return left < right


def _constraint(match: re.Match[str]) -> Constraint | None:
    comparator, value, pct, term = match.groups()
    for key, (pattern, _) in SHOTS.items():
        if (
            re.fullmatch(pattern, term)
            or term == "three"
            and key == "three_pointers"
            or term == "the line"
            and key == "free_throws"
        ):
            return Constraint(key, comparator, window_count(value), bool(pct))
    if not pct:
        for key, pattern in COUNTS.items():
            if re.fullmatch(pattern, term):
                return Constraint(key, comparator, window_count(value), False)
    return None


async def _thresholds(
    tools: AnalystTools, base: ResolvedQuery, limits: list[Constraint], memory: dict[str, Any]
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
    if "%" in tools.question:
        q = normalize_text(tools.question.replace("%", " percent "))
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
    limits = list(_LIMIT.finditer(q))
    if (
        limits
        and (kind == "filter" or len(limits) > 1 or any(m[4] != "points" for m in limits))
        and re.search(r"\b(?:how many|how often|count)\b", q)
    ):
        if re.search(r"\b(?:or|attempted|opponents?|allowed|held|hold)\b", q):
            return None
        parsed = [c for m in limits if (c := _constraint(m))]
        if len(parsed) != len(limits) or len(parsed) != len(
            re.findall(r"\b(?:at least|at most|more than|fewer than|under|over)\b", q)
        ):
            return None
        return await _thresholds(tools, base, parsed, memory if kind == "filter" else {})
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
    if (
        prior
        and (before := _BEFORE.search(q))
        and prior.relative_game_count
        and prior.relative_game_position == "last"
        and not explicit_phase(q)
    ):
        count = window_count(before[1] or before[2])
        unrestricted = prior.model_copy(
            update={"relative_game_count": None, "relative_game_position": None, "game_ids": []}
        )
        games = {g.id: g for g in tools.selected_games(unrestricted) if g.status == "final"}
        ids = list(games)
        if prior.player_window:
            observed, _, _ = observed_appearances(tools, prior.player_ids[0], games)
            ids = [s.game_id for s, _ in observed]
        stop = max(0, len(ids) - prior.relative_game_count)
        ids = ids[max(0, stop - count) : stop]
        if not (named or old.measures):
            return None
        spec = MeasureSet(measures=named or old.measures)
        label = f"preceding {count} {'appearances' if prior.player_window else 'games'}"
        if ids:
            label += f" ({games[ids[0]].game_date} to {games[ids[-1]].game_date})"
        groups = [Population(label, unrestricted, frozenset(ids))]
        return Selection(
            unrestricted,
            spec,
            await calculate(tools, spec, groups, base.player_ids),
            {"kind": "game", "groups": {label: ids}},
        )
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
    buckets: dict[str, list[int]] = defaultdict(list)
    for game in tools.selected_games(base):
        if game.status == "final":
            buckets[game.game_date.isoformat()[: 7 if unit == "month" else 10]].append(game.id)
    groups = [Population(label, base, frozenset(ids)) for label, ids in buckets.items()]
    claims = await calculate(tools, spec, groups, base.player_ids)
    field = f"{metric}:{spec.measures[0].mode}"
    scored = [
        (c.value[field]["value"], c, g.label)
        for c, g in zip(claims, groups, strict=True)
        if isinstance(c.value, dict) and c.value[field]["value"] is not None
    ]
    if not scored:
        return None
    best = (min if re.search(r"\b(?:lowest|worst|fewest)\b", q) else max)(v for v, _, _ in scored)
    winners = {label: buckets[label] for v, c, label in scored if v == best}
    return Selection(
        base, spec, [c for v, c, label in scored if v == best], {"kind": unit, "groups": winners}
    )
