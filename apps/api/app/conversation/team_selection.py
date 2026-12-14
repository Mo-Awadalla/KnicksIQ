"""Resolve the two sides of a team comparison before calculating either side."""

from __future__ import annotations

import re
from typing import Any

from app.conversation.measure_calculation import Population, calculate
from app.conversation.measure_request import Measure, MeasureSet
from app.models.box_score import TeamGameStat
from app.services.analyst_provenance import team_stat_projection
from app.services.analyst_team_splits import capture_row_evidence
from app.services.analyst_tools import AnalystTools
from app.services.evidence_contracts import VerifiedClaim
from app.services.query_operations import without_outcome_rates
from app.services.query_resolution import ResolvedQuery
from app.services.season_scope import explicit_phase, playoff_round, round_label
from app.services.team_aliases import TEAM_ALIASES
from sqlalchemy import select

Result = tuple[ResolvedQuery, MeasureSet, list[VerifiedClaim], dict[str, Any]]
_RECORD = MeasureSet(measures=(Measure(key="record", mode="total"),))
_BOX = frozenset(
    {
        "rebounds",
        "defensive_rebounds",
        "offensive_rebounds",
        "turnovers",
        "assists",
        "blocks",
        "steals",
    }
)
_OPPONENT = re.compile(r"\b(?:opponents?|other team|other side|opposition)\b")


async def _relative_record(
    tools: AnalystTools,
    base: ResolvedQuery,
    metric: str,
    more: bool,
) -> Result | None:
    games = {g.id: g for g in tools.selected_games(base) if g.status == "final"}
    rows = list(
        await tools.db.scalars(
            select(TeamGameStat).where(
                TeamGameStat.release_id == tools.release.id,
                TeamGameStat.game_id.in_(games),
            )
        )
    )
    stats = {(r.game_id, r.team_id): getattr(r, metric) for r in rows}
    selected = set()
    for gid, g in games.items():
        opponent = g.away_team_id if g.home_team_id == "NYK" else g.home_team_id
        if (gid, opponent) not in stats or (gid, "NYK") not in stats:
            return None
        difference = stats[gid, "NYK"] - stats[gid, opponent]
        if difference and (difference > 0) == more:
            selected.add(gid)
    direction = "more" if more else "fewer"
    label = f"with {direction} {metric.replace('_', ' ')} than the opponent (ties excluded)"
    group = Population(label, base, frozenset(selected))
    claims = await calculate(tools, _RECORD, [group], [])
    evidence = [
        capture_row_evidence(
            tools,
            games[row.game_id],
            row,
            collection="team_game_stats",
            canonical_id=f"team:{games[row.game_id].nba_game_id}:{row.team_id}",
            project=team_stat_projection,
        )
        for row in rows
    ]
    claim = tools.claim(
        subject="team:NYK",
        metric="relative_record",
        value=claims[0].value,
        unit="record",
        games=[g for gid, g in games.items() if gid in selected],
        evidence=evidence + [tools.receipt(g) for g in games.values()],
        statement=claims[0].statement,
        scope=base,
        sample=len(selected),
        denominator=len(games),
        considered_game_ids=list(games),
        eligibility={"metric": metric, "comparison": direction},
    )
    return base, _RECORD, [claim], {"kind": "relative", "metric": metric}


async def team_selection(
    tools: AnalystTools,
    q: str,
    base: ResolvedQuery,
    prior: ResolvedQuery | None,
    named: tuple[Measure, ...],
    memory: dict[str, Any],
) -> Result | None:
    keys = {m.key for m in named}
    if (
        prior
        and prior.season_type == "playoffs"
        and prior.date_start
        and prior.date_end
        and prior.operation in {"points_allowed", "points_average", "team_record"}
        and re.search(r"\b(?:rest of (?:the |their )?|remaining )(?:playoffs|postseason)\b", q)
        and not keys - {"games"}
    ):
        whole = prior.model_copy(update={"game_ids": [], "date_start": None, "date_end": None})
        earlier = frozenset(g.id for g in tools.selected_games(prior))
        rest = frozenset(g.id for g in tools.selected_games(whole)) - earlier
        groups = [Population("", prior), Population("remaining games", whole, rest)]
        key = "points_allowed" if prior.operation == "points_allowed" else "points"
        spec = (
            _RECORD
            if prior.operation == "team_record"
            else MeasureSet(measures=(Measure(key=key, mode="average"),))
        )
        return whole, spec, await calculate(tools, spec, groups, []), {}
    comparison = re.search(r"\b(more|fewer|less)\b", q)
    if comparison:
        if (
            memory.get("kind") == "relative"
            and prior
            and not explicit_phase(q)
            and not keys - {"record", memory["metric"]}
        ):
            return await _relative_record(tools, prior, memory["metric"], comparison[1] == "more")
        if _OPPONENT.search(q) and "record" in keys and len(keys) == 2 and keys & _BOX:
            return await _relative_record(
                tools, base, next(iter(keys & _BOX)), comparison[1] == "more"
            )
    if _OPPONENT.search(q) and keys and keys <= _BOX and len(base.game_ids) == 1:
        games = tools.selected_games(base)
        if len(games) != 1:
            return None
        game = games[0]
        other = game.away_team_id if game.home_team_id == "NYK" else game.home_team_id
        spec = MeasureSet(measures=named)
        groups = [Population(str(game.game_date), base, team=team) for team in ("NYK", other)]
        return base, spec, await calculate(tools, spec, groups, []), {}
    stage = playoff_round(q)
    series = (
        memory.get("kind") == "series" and prior and re.search(r"\b(?:that|the|this) series\b", q)
    )
    if (stage and re.search(r"\b(?:who|which team) did .{1,40} (?:play|face)\b", q)) or (
        series and re.search(r"\b(?:how many games|how long)\b", q)
    ):
        if series and prior:
            base = prior
        games = [g for g in tools.selected_games(base) if g.status == "final"]
        opponents = {g.away_team_id if g.home_team_id == "NYK" else g.home_team_id for g in games}
        if len(opponents) != 1 or not base.date_start or not base.date_end:
            return None
        opponent = opponents.pop()
        name = next(
            (
                alias.title()
                for alias, code in TEAM_ALIASES.items()
                if code == opponent and len(alias) > 3
            ),
            opponent,
        )
        label = round_label(stage) if stage else memory["label"]
        text = (
            f"The Knicks played {name} ({opponent}) in the {label}. "
            f"The series lasted {len(games)} games."
        )
        claim = tools.claim(
            subject="team:NYK",
            metric="series_games",
            value=len(games),
            unit="games",
            games=games,
            evidence=[tools.receipt(g) for g in games],
            statement=text,
            scope=base,
            sample=len(games),
            denominator=None,
        )
        return base, MeasureSet(measures=()), [claim], {"kind": "series", "label": label}
    if (
        not keys
        and tools.scope is not None
        and not tools.scope.requires_clarification
        and not tools.scope.operation_reason
        and not base.threshold
        and not memory
        and not base.relative_game_count
        and re.search(r"\bhow many\b", q)
        and re.search(r"\b(?:wins?|won|losses|lost)\b", without_outcome_rates(q))
        and not (prior and prior.threshold)
        and not re.search(
            r"\b(?:in a row|straight|margin|by|over|under|at least|consecutive|"
            r"streak|scor\w*|more than)\b",
            q,
        )
    ):
        base = base.model_copy(update={"game_result": None, "game_ids": []})
        return base, _RECORD, await calculate(tools, _RECORD, [Population("", base)], []), {}
    return None
