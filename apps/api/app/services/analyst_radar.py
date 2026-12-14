"""Use drift to select an angle. Only the archive comparison can issue a claim."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from app.core.config import get_settings
from app.services.analyst_exploration import compare_cohorts
from app.services.analyst_matchups import matchup_report
from app.services.analyst_profiles import drifts
from app.services.analyst_stat_metrics import METRICS, RADAR_METRICS, measure
from app.services.analyst_stat_windows import populations
from app.services.evidence_contracts import (
    Candidate,
    CohortCall,
    SampleFloor,
    StatWindow,
    ToolResult,
)
from app.services.qdrant_client import get_qdrant_client
from app.services.query_comparison_specs import ComparisonFilters
from qdrant_client.http.exceptions import ApiException
from sqlalchemy.exc import SQLAlchemyError

if TYPE_CHECKING:
    from app.services.analyst_tools import AnalystTools

logger = logging.getLogger(__name__)


async def _matchup(tools: AnalystTools, opponent: str, player: int) -> ToolResult | None:
    nba_id = next(
        (p.nba_player_id for stat, p in tools.rows if p.id == player and stat.team_id == "NYK"),
        None,
    )
    if not nba_id:
        return None
    report = await matchup_report(
        tools.db,
        get_qdrant_client(),
        tools.season,
        str(nba_id),
        opponent,
        release=tools.release.version,
    )
    if not report or not report["direct"]:
        return None
    registry = METRICS | RADAR_METRICS
    metric = next((k for k in report["surprises"] if k in registry), None)
    if not metric:
        return None
    games = [
        g for g in tools.games if g.status == "final" and "NYK" in (g.home_team_id, g.away_team_id)
    ]
    filters = ComparisonFilters(season_type="regular")
    claims, evidence = [], {}
    for group, teams in (("direct", [opponent]), ("pooled", [opponent, *report["peers"]])):
        call = CohortCall.model_validate(
            {
                "name": "compare_stats",
                "entity_type": "player",
                "entity_id": str(player),
                "target_window": {"type": "opponents"},
                "baseline_window": {"type": "season"},
                "metrics": [metric],
                "opponent_filter": {"team_ids": teams},
                "min_sample": {"games": 5, "minutes": 100},
            }
        )
        pair = await populations(tools, call, filters, games)
        if isinstance(pair, ToolResult):
            return None
        label = (
            f"against {opponent} alone"
            if group == "direct"
            else (f"against {opponent} plus six similar defenses, not {opponent} alone")
        )
        result = await measure(
            tools, call, pair, filters, {metric: registry[metric]}, ("regular season", label)
        )
        if not result.claims:
            return None
        value = result.claims[0].value
        observed = next((r for r in report[group] if r["metric"] == metric), None)
        if (
            not observed
            or not isinstance(value, dict)
            or value["sample_size_games"] != observed["games"]
            or value["target_value"] != round(observed["observed"], 4)
        ):
            return None
        claims.extend(result.claims)
        evidence.update((item.evidence_id, item) for item in result.evidence)
    fact = Candidate(
        fact_id=f"{tools.release.version}:peers:{report['generation']}:{opponent}:{player}",
        fact_family="defensive_peers",
        subject_id=f"player:{player}",
        metric=metric,
        window={"direct": opponent, "additional_opponents": report["peers"]},
        baseline=[],
        claim_ids=[c.claim_id for c in claims],
        extreme_selected=True,
        selection_reason="A defense-adjusted residual suggested this metric. The peer group "
        "adds context only. It cannot establish significance, scheme or a causal effect.",
    )
    tools.candidates[fact.fact_id] = fact
    return ToolResult(
        status="ok",
        candidates=[fact],
        claims=claims,
        evidence=list(evidence.values()),
        message=f"Lead with {opponent} alone and sample size. Label the wider pool separately.",
        scope={"release": tools.release.version, "season_type": "regular"},
    )


async def radar_discovery(tools: AnalystTools) -> ToolResult | None:
    scope = tools.scope
    if (
        not get_settings().analyst_radar_enabled
        or not scope
        or scope.requires_clarification
        or scope.operation_reason
        or len(scope.player_ids) > 1
        or len(scope.team_ids) > 1
        or tools.db.get_bind().dialect.name != "postgresql"
    ):
        return None
    if (
        scope.season_type not in (None, "regular")
        or scope.comparison
        or scope.stat
        or scope.metric
        or scope.periods
        or scope.relative_game_count
        or scope.home_away
        or scope.game_result
        or scope.date_start
        or scope.date_end
        or scope.threshold
    ):
        return None
    regular = {g.id for g in tools.games if g.season_type == "regular" and g.status == "final"}
    if scope.opponent_id:
        if len(scope.player_ids) != 1 or tools.different:
            return None
        eligible = {
            g.id
            for g in tools.games
            if scope.opponent_id in (g.home_team_id, g.away_team_id)
            and (not scope.season_type or g.season_type == scope.season_type)
        }
        if scope.game_ids and set(scope.game_ids) != eligible:
            return None
    elif scope.game_ids and set(scope.game_ids) != regular:
        return None
    try:
        # A missing optional schema must not leave the archive transaction aborted.
        async with tools.db.begin_nested():
            async with asyncio.timeout(2):
                if scope.opponent_id:
                    return await _matchup(tools, scope.opponent_id, scope.player_ids[0])
                changes = await drifts(
                    tools.db, get_qdrant_client(), tools.season, tools.release.version
                )
    except (ApiException, SQLAlchemyError, TimeoutError, ValueError, KeyError) as exc:
        logger.warning("analyst_radar_unavailable", extra={"error_type": type(exc).__name__})
        return None
    players = {str(p.nba_player_id): p.id for row, p in tools.rows if row.team_id == "NYK"}
    seen = set(tools.state.get("delivered_fact_ids", ()))
    candidates, claims, evidence = [], [], {}
    for change in changes:
        player = players.get(change["entity_id"])
        if not player or (scope.player_ids and player not in scope.player_ids):
            continue
        fact = f"{tools.release.version}:drift:{change['generation']}:{player}"
        if fact in seen:
            continue
        metrics = [
            f["metric"]
            for f in change["features"]
            if f["metric"] in RADAR_METRICS or f["metric"] in METRICS
        ]
        if not metrics:
            continue
        call = CohortCall.model_validate(
            {
                "name": "compare_stats",
                "entity_type": "player",
                "entity_id": str(player),
                "target_window": StatWindow(type="last_n", value=15),
                "baseline_window": StatWindow(type="season"),
                "metrics": metrics,
                "min_sample": SampleFloor(games=10, minutes=150),
            }
        )
        result = await compare_cohorts(tools, call, regular_only=True)
        for claim in result.claims:
            v = claim.value
            if (
                not isinstance(v, dict)
                or v["low_sample_warning"]
                or not v["delta"]
                or v["baseline_sample_size"] != change["games"]
            ):
                continue
            key = claim.metric_id.removeprefix("cohort:")
            driver = next(f for f in change["features"] if f["metric"] == key)
            if v["delta"] * driver["delta_z"] <= 0:
                continue
            candidate = Candidate(
                fact_id=fact,
                fact_family="profile_drift",
                subject_id=claim.subject_id,
                metric=key,
                window={"regular_season_appearances": 15},
                baseline=claim.baseline_claim_ids,
                claim_ids=[claim.claim_id],
                selection_reason="One of the largest changes in a player's profile. "
                "The box scores verify the comparison, not a cause or a ranking.",
                extreme_selected=True,
            )
            candidates.append(candidate)
            claims.append(claim)
            tools.candidates[fact] = candidate
            evidence.update((r.evidence_id, r) for r in result.evidence)
            break
        if len(candidates) == 3:
            break
    if not candidates:
        return None
    return ToolResult(
        status="ok",
        message=f"Last 15 appearances in {tools.season} versus the inclusive regular season. "
        "Use the archived season label. These are not live updates.",
        candidates=candidates,
        claims=claims,
        evidence=list(evidence.values()),
        scope={"release": tools.release.version, "season_type": "regular"},
    )
