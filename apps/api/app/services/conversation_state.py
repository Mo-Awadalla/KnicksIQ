"""The scope a resolved query leaves for the next one."""

from __future__ import annotations

from datetime import date
from typing import Literal

from app.services.query_resolution import ResolvedQuery
from app.services.season_scope import SeasonFilter
from pydantic import BaseModel, ConfigDict, Field


class ConversationState(BaseModel):
    """Browser-carried conversation scope with bounded collections."""

    model_config = ConfigDict(extra="forbid")

    player_ids: list[int] = Field(default_factory=list, max_length=200)
    game_ids: list[int] = Field(default_factory=list, max_length=200)
    opponent_id: str | None = Field(default=None, max_length=16)
    date_start: date | None = None
    date_end: date | None = None
    periods: list[int] = Field(default_factory=list, max_length=16)
    season_type: SeasonFilter | None = None
    home_away: Literal["home", "away"] | None = None
    game_result: Literal["W", "L"] | None = None
    metric: str | None = Field(default=None, max_length=64)
    route: str | None = Field(default=None, max_length=64)
    data_version: str | None = Field(default=None, max_length=64)
    discovery_question: str | None = Field(default=None, max_length=1200)
    seen_fact_ids: list[str] = Field(default_factory=list, max_length=200)


def state_from_resolved(resolved: ResolvedQuery) -> ConversationState:
    return ConversationState(
        player_ids=resolved.player_ids,
        game_ids=resolved.game_ids,
        opponent_id=resolved.opponent_id,
        date_start=resolved.date_start,
        date_end=resolved.date_end,
        periods=resolved.periods,
        season_type=resolved.season_type,
        home_away=resolved.home_away,
        game_result=resolved.game_result,
        metric=resolved.metric,
        route=resolved.intent,
        data_version=resolved.data_version,
    )
