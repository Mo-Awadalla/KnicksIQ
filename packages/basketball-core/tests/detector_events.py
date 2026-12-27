"""Build a fresh scored or non-scoring event for detector tests."""

from __future__ import annotations

from basketball_core.models.event import EventType, GameEvent, ShotResult, ShotType


def make_event(
    seq: int,
    period: int,
    clock: str,
    team_id: str | None,
    event_type: EventType,
    *,
    points: int = 0,
    home_score: int = 0,
    away_score: int = 0,
) -> GameEvent:
    shot_type = (
        ShotType.TWO_POINT if points == 2 else (ShotType.THREE_POINT if points == 3 else None)
    )
    return GameEvent(
        game_id=1,
        sequence=seq,
        period=period,
        clock=clock,
        team_id=team_id,
        event_type=event_type,
        home_score=home_score,
        away_score=away_score,
        score_margin=home_score - away_score,
        shot_type=shot_type,
        shot_result=ShotResult.MADE if points > 0 else None,
    )
