"""Analyst calculations. Each claim names the operation and population it used.

Team aggregates live here; player aggregates, rankings and splits are cohesive
operation modules the dispatcher in `team` composes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from app.models.game import Game
from app.services.analyst_claim_support import team_claim, team_measure, team_totals
from app.services.analyst_rankings import (
    DEFENSIVE_EXTREME,
    MARGIN_EXTREMES,
    SCORING_EXTREMES,
    extremes,
    streaks,
    swings,
)
from app.services.analyst_team_splits import period_scoring, result_split, threshold_count
from app.services.evidence_contracts import ToolResult
from app.services.query_operations import STREAK_OPERATIONS
from app.services.query_resolution import ResolvedQuery

if TYPE_CHECKING:
    from app.services.analyst_tools import AnalystTools

__all__ = ["team"]


_AGGREGATE_METRICS: dict[str | None, tuple[str, ...]] = {
    None: ("wins", "losses", "points", "margin"),
    "team_record": ("wins", "losses"),
    "win_count": ("wins",),
    "loss_count": ("losses",),
    "game_count": ("games",),
    "points_total": ("points",),
    "points_average": ("points_per_game",),
    "points_allowed": ("points_allowed",),
    "average_margin": ("margin_per_game",),
}


def _aggregate(
    tools: AnalystTools,
    scope: ResolvedQuery,
    population: list[Game],
    aggregation: Literal["average", "total"],
) -> ToolResult:
    requested = scope.requested_measures
    pinned_score_only = (
        scope.operation is None
        and not requested
        and bool(scope.game_ids)
        and scope.game_result is None
        and len(population) == 1
    )
    operations: tuple[str | None, ...] = (
        ()
        if pinned_score_only
        else tuple(measure.operation for measure in requested)
        if requested
        else (scope.operation,)
    )
    if any(operation not in _AGGREGATE_METRICS for operation in operations):
        return ToolResult(
            status="unsupported_metric_or_scope",
            message="That operation is not computed from final scores.",
            scope=scope.model_dump(mode="json"),
        )
    games = population
    evidence = [tools.receipt(g) for g in games]
    totals = team_totals(tools, games)
    claims = []
    if scope.operation is None and not requested and len(games) == 1:
        game = games[0]
        claims.append(
            team_claim(
                tools,
                scope,
                population=population,
                metric="game_score",
                value={
                    "nba_game_id": game.nba_game_id,
                    "game_date": game.game_date.isoformat(),
                    "home_team_id": game.home_team_id,
                    "away_team_id": game.away_team_id,
                    "home_score": game.home_score,
                    "away_score": game.away_score,
                },
                unit="scoreline",
                statement=(
                    f"Final score on {game.game_date}: {game.away_team_id} "
                    f"{game.away_score}, {game.home_team_id} {game.home_score}."
                ),
                games=games,
                evidence=evidence,
            )
        )
    for index, operation in enumerate(operations):
        measure_aggregation = (
            requested[index].aggregation or aggregation if requested else aggregation
        )
        for metric in _AGGREGATE_METRICS[operation]:
            if measure_aggregation == "average" and metric in {
                "points",
                "points_allowed",
                "margin",
            }:
                metric += "_per_game"
            value, unit, numerator = team_measure(totals, metric)
            claims.append(
                team_claim(
                    tools,
                    scope,
                    population=population,
                    metric=metric,
                    value=value,
                    unit=unit,
                    statement=(
                        f"Knicks {metric.replace('_', ' ')}: {value} over {len(games)} "
                        "archived games."
                    ),
                    games=games,
                    evidence=evidence,
                    numerator=numerator,
                    decimals=1 if metric.endswith("_per_game") else None,
                    operation=operation,
                )
            )
    return ToolResult(
        status="ok",
        message=(
            f"Computed from all {len(games)} games this scope admits; "
            "retrieval is not the denominator."
        ),
        claims=claims,
        evidence=evidence,
        scope=scope.model_dump(mode="json"),
    )


async def team(
    tools: AnalystTools,
    scope: ResolvedQuery,
    aggregation: Literal["average", "total"] = "total",
) -> ToolResult:
    """Answer the request's operation from the complete considered population."""
    operation = scope.operation
    if operation == "game_swings":
        return await swings(tools, scope)
    if operation == "period_scoring":
        return await period_scoring(tools, scope)
    if operation == "result_split":
        return await result_split(tools, scope)
    population = tools.considered_games(scope)
    if not population:
        return ToolResult(
            status="no_matching_results",
            message="No archived games match this scope; this is not evidence that no such "
            "games occurred.",
            scope=scope.model_dump(mode="json"),
        )
    if operation == "score_threshold":
        return threshold_count(tools, scope, population)
    if operation in STREAK_OPERATIONS:
        return streaks(tools, scope, population)
    if operation in SCORING_EXTREMES | MARGIN_EXTREMES | DEFENSIVE_EXTREME:
        return extremes(tools, scope, population)
    return _aggregate(tools, scope, population, aggregation)
