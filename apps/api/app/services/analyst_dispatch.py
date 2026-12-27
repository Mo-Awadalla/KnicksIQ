"""Analyst dispatch. The request's operation decides the calculation."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from app.services.evidence_contracts import ToolCall, ToolResult
from app.services.query_operations import TEAM_OPERATIONS
from app.services.query_resolution import resolve_query

if TYPE_CHECKING:
    from app.services.analyst_tools import AnalystTools
from app.services.analyst_calculations import team
from app.services.analyst_comparisons import compare
from app.services.analyst_discovery import discover
from app.services.analyst_game_summary import game_summary
from app.services.analyst_player_stats import leaderboard, player, player_threshold


def season_matches(tools: AnalystTools) -> bool:
    """Whether both request fields and explicit season text match this release."""
    return tools.season == tools.release.season and all(
        season == tools.release.season
        for season in re.findall(r"\b20\d{2}-\d{2}(?!-\d{2})\b", tools.question)
    )


async def execute_call(tools: AnalystTools, call: ToolCall) -> ToolResult:
    assert tools.scope is not None
    if tools.scope.requires_clarification:
        return ToolResult(
            status="ambiguous_entity",
            message=tools.scope.clarification_question or "Which subject did you mean?",
            choices=tools.scope.clarification_options,
            scope={"release": tools.release.version, **tools.scope.model_dump(mode="json")},
        )
    if tools.scope.operation_reason:
        # An unsupported ranking never becomes season totals.
        return ToolResult(
            status="unsupported_metric_or_scope",
            message=tools.scope.operation_reason,
            scope=tools.scope.model_dump(mode="json"),
        )
    if not season_matches(tools):
        return ToolResult(
            status="unsupported_metric_or_scope",
            message=f"Available season: {tools.release.season}.",
        )
    # Resolve model suggestions locally, but they may only narrow the user's scope.
    scope = (
        tools.scope
        if call.question == tools.question
        else await resolve_query(
            tools.db,
            call.question,
            intent=call.name,
            data_version=tools.release.version,
            previous_phase=tools.scope.season_type,
        )
    )
    if scope.requires_clarification:
        return ToolResult(
            status="ambiguous_entity",
            message=scope.clarification_question or "Which subject did you mean?",
            choices=scope.clarification_options,
            scope={"release": tools.release.version, **scope.model_dump(mode="json")},
        )
    if scope is not tools.scope:
        # A narrower lookup may fill absent filters, never replace the fan's calculation.
        updates = {
            key: getattr(tools.scope, key)
            for key in (
                "operation",
                "operation_reason",
                "clarification_question",
                "comparison",
                "requested_measures",
                "metric",
                "stat",
                "threshold",
                "aggregation",
                "relative_game_count",
                "relative_game_position",
                "team_game_window",
            )
        }
        for key in (
            "player_ids",
            "game_ids",
            "season_type",
            "opponent_id",
            "home_away",
            "game_result",
            "date_start",
            "date_end",
            "periods",
        ):
            if authoritative := getattr(tools.scope, key):
                updates[key] = authoritative
        scope = scope.model_copy(update=updates)
    # A requested aggregation is authoritative; when the request states none, the tool
    # call's documented default chooses the presentation (never a different stat/window).
    aggregation = scope.aggregation or call.aggregation
    if scope.periods and call.name != "search_archive" and scope.operation != "period_scoring":
        return ToolResult(
            status="unsupported_metric_or_scope",
            message="These calculations support full-game box scores only.",
        )
    if scope.operation == "player_leaderboard":
        # A leaderboard ranks every game its filters admit; a scope the model narrowed
        # must not shrink that population.
        return leaderboard(tools, scope, aggregation)
    if scope.operation == "player_threshold":
        return player_threshold(tools, scope)
    if scope.comparison is not None:
        # A recognized grouped comparison answers from its own groups, never from a
        # generic aggregate over the union.
        return await compare(tools, scope)
    games = tools.selected_games(scope)
    if scope.operation == "player_game_summary":
        # The operation decides that a broad performance ask is one pinned game's own
        # statline: neither the tool the model picked nor a paraphrase can widen it to a
        # population, and a scope without exactly one game clarifies instead of guessing.
        return game_summary(tools, scope, games)
    if not games and call.name != "get_team_stats":
        return ToolResult(
            status="no_matching_results",
            message="No archived games match this scope; this is not evidence "
            "that no such games occurred.",
            scope=scope.model_dump(mode="json"),
        )
    if call.name == "search_archive":
        return await tools.search(call, scope, games)
    if call.name == "discover_facts":
        return discover(tools, scope, games)
    if call.name == "get_team_stats" or scope.operation in TEAM_OPERATIONS:
        # A team operation is answered from the complete population even when the model
        # reached for a player tool, and a generic team question keeps the documented
        # aggregate rather than asking which player was meant.
        return await team(tools, scope, aggregation)
    if not scope.player_ids:
        return ToolResult(
            status="ambiguous_entity",
            message="Which Knicks player?",
            choices=sorted({p.full_name for _, p in tools.rows}),
        )
    return player(tools, scope, games, scope.metric or "points", aggregation)
