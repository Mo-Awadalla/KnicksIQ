"""Load and verify canonical SQL rows for local restore mapping."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.evaluation.observations import canonical_digest as digest
from app.models import Game, GameEvent
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload


@dataclass(frozen=True)
class SqlRow:
    canonical_id: str
    collection: str
    projection: dict[str, Any]
    row_id: int
    release_id: int
    game_id: int
    player_id: int | None


def row_receipt(release: str, collection: str, game_id: int, runtime_id: int) -> str:
    """The release-scoped receipt id for one canonical SQL row."""
    if collection == "game_events":
        return f"{release}:events:{game_id}:{runtime_id}"
    if collection == "games":
        return f"{release}:game:{game_id}"
    if collection == "player_game_stats":
        return f"{release}:game:{game_id}:player:{runtime_id}"
    segment, marker = {
        "team_game_stats": ("team_box", "team"),
        "period_scores": ("period", "period"),
    }[collection]
    return f"{release}:{segment}:{game_id}:{marker}:{runtime_id}"


def event_projection(game: Game, event: GameEvent) -> dict[str, Any]:
    """Project a loaded event into the canonical bundle row, including NBA identities."""
    return {
        "nba_game_id": game.nba_game_id,
        "sequence": event.sequence,
        "period": event.period,
        "clock": event.clock,
        "nba_player_id": event.player.nba_player_id if event.player else None,
        "team_id": event.team_id,
        "event_type": event.event_type,
        "description": event.description,
        "home_score": event.home_score,
        "away_score": event.away_score,
        "score_margin": event.score_margin,
        "shot_type": event.shot_type,
        "shot_result": event.shot_result,
        "shot_distance_ft": event.shot_distance_ft,
    }


async def load_event_rows(
    session: AsyncSession,
    release_id: int,
    game_by_id: dict[int, Game],
    actual: dict[str, dict[str, list[SqlRow]]],
    problems: list[str],
) -> None:
    events = (
        await session.execute(
            select(GameEvent)
            .join(Game, GameEvent.game_id == Game.id)
            .where(Game.release_id == release_id)
            .options(selectinload(GameEvent.player))
        )
    ).scalars()
    for event in events:
        game = game_by_id.get(event.game_id)
        if game is None:
            problems.append(f"game_events:{event.id}: game {event.game_id} is not in this release")
            continue
        canonical = f"event:{game.nba_game_id}:{event.sequence}"
        projection = event_projection(game, event)
        actual["game_events"].setdefault(canonical, []).append(
            SqlRow(
                canonical, "game_events", projection, event.id, release_id, game.id, event.player_id
            )
        )


def verify_rows(
    expected: dict[str, dict[str, dict[str, Any]]],
    actual: dict[str, dict[str, list[SqlRow]]],
    problems: list[str],
) -> tuple[dict[str, SqlRow], dict[str, int]]:
    verified_rows: dict[str, SqlRow] = {}
    counts: dict[str, int] = {}
    for collection, expected_rows in expected.items():
        counts[collection] = len(expected_rows)
        for canonical, raw in expected_rows.items():
            found = actual[collection].get(canonical, [])
            if not found:
                problems.append(f"{canonical}: missing SQL row")
                continue
            if len(found) > 1:
                problems.append(f"{canonical}: duplicate SQL rows")
                continue
            row = found[0]
            differing = [
                field for field, value in raw.items() if row.projection.get(field) != value
            ]
            if differing:
                problems.extend(
                    f"{canonical}: field {field} differs "
                    f"(sql={row.projection.get(field)!r}, bundle={raw[field]!r})"
                    for field in differing
                )
                continue
            if digest(row.projection) != digest(raw):
                problems.append(f"{canonical}: canonical row digest differs")
                continue
            verified_rows[canonical] = row
        for canonical in actual[collection]:
            if canonical not in expected_rows:
                problems.append(f"{canonical}: extra SQL row")
    return verified_rows, counts
