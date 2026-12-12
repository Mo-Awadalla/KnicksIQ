from __future__ import annotations

import re
from typing import TYPE_CHECKING

from app.models.box_score import PlayerGameStat
from app.models.game import Game
from app.services.analyst_exploration import compare_cohorts, comparison_split
from app.services.evidence_contracts import CohortCall, SampleFloor, StatWindow, ToolResult
from app.services.query_comparisons import all_star_break
from app.services.query_operations import normalize_text
from sqlalchemy import func, select

if TYPE_CHECKING:
    from app.services.analyst_tools import AnalystTools


async def hidden_shift(tools: AnalystTools) -> ToolResult | None:
    scope = tools.scope
    assert scope is not None
    q = normalize_text(tools.question)
    if not (
        re.search(r"\b(?:who|which player|which knick)\b", q)
        and re.search(r"\b(?:hides?|hidden|masks?|misses|beyond)\b", q)
        and scope.metric == "points"
        and not scope.player_ids
        and scope.season_type in {None, "regular"}
        and comparison_split(tools) == "all_star"
        and not any(
            (
                scope.stat,
                scope.date_end,
                scope.opponent_id,
                scope.home_away,
                scope.game_result,
                scope.relative_game_count,
                scope.comparison,
            )
        )
    ):
        return None
    regular = [g for g in tools.games if g.status == "final" and g.season_type == "regular"]
    before, after = all_star_break(regular)
    if not before or not after or scope.date_start not in {None, after}:
        return ToolResult(status="unsupported_metric_or_scope", message="No clear All-Star split.")
    if scope.game_ids and set(scope.game_ids) != {
        g.id
        for g in tools.games
        if (not scope.date_start or g.game_date >= scope.date_start)
        and (not scope.season_type or g.season_type == scope.season_type)
    }:
        return None
    box = PlayerGameStat
    floor = SampleFloor(games=5, minutes=100)
    attempts = func.sum(box.field_goals_attempted)
    halves = (
        select(
            box.player_id.label("player"),
            func.avg(box.points).label("points"),
            (100.0 * func.sum(box.three_pointers_attempted) / func.nullif(attempts, 0)).label(
                "share"
            ),
        )
        .join(Game, Game.id == box.game_id)
        .where(
            box.release_id == tools.release.id,
            box.team_id == "NYK",
            box.minutes > 0,
            Game.id.in_([g.id for g in regular]),
        )
        .group_by(box.player_id)
        .having(func.count() >= floor.games, func.sum(box.minutes) >= floor.minutes, attempts >= 25)
    )
    pre = halves.where(Game.game_date <= before).subquery()
    post = halves.where(Game.game_date >= after).subquery()
    swing = func.abs(post.c.share - pre.c.share)
    player = await tools.db.scalar(
        select(pre.c.player)
        .join(post, pre.c.player == post.c.player)
        .where(func.abs(post.c.points - pre.c.points) < 1, swing > 0)
        .order_by(swing.desc(), pre.c.player)
        .limit(1)
    )
    if player is None:
        return ToolResult(
            status="no_matching_results",
            message=(
                "No qualifying shift in the share of threes with scoring within a point per game. "
                "That does not rule out a change in other parts of the game."
            ),
        )
    tools.scope = scope.model_copy(
        update={
            "player_ids": [player],
            "season_type": "regular",
            "date_start": None,
            "game_ids": [],
        }
    )
    return await compare_cohorts(
        tools,
        CohortCall(
            name="compare_stats",
            entity_id=str(player),
            entity_type="player",
            metrics=["points_per_game", "3pa_rate"],
            min_sample=floor,
            baseline_window=StatWindow(type="pre_asb"),
            target_window=StatWindow(type="post_asb"),
        ),
    )
