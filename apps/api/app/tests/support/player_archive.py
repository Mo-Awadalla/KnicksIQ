"""Seed release-scoped player box scores for integration contracts."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date

import httpx
from app.models.box_score import PlayerGameStat
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.models.player import Player
from app.tests.support.analyst_archive import active_release
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


async def _seed_release_stats(db_session) -> tuple[DatasetRelease, Player]:
    release = await active_release(db_session, "analytics-test", "a" * 64)
    player = (
        await db_session.execute(select(Player).where(Player.full_name == "Jalen Brunson"))
    ).scalar_one()
    towns = (
        await db_session.execute(select(Player).where(Player.full_name == "Karl-Anthony Towns"))
    ).scalar_one()
    for index, (minutes, points) in enumerate(((34.0, 20), (0.0, 0), (36.0, 30)), start=1):
        game = Game(
            release_id=release.id,
            nba_game_id=f"analytics-{index}",
            season="2025-26",
            game_date=date(2026, 1, index),
            home_team_id="NYK",
            away_team_id="BOS",
            home_score=110 + index,
            away_score=100,
            status="final",
            season_type="regular",
            source_name="test",
            source_game_id=f"analytics-{index}",
        )
        db_session.add(game)
        await db_session.flush()
        db_session.add(
            PlayerGameStat(
                release_id=release.id,
                game_id=game.id,
                player_id=player.id,
                team_id="NYK",
                minutes=minutes,
                points=points,
                field_goals_attempted=10,
            )
        )
        db_session.add(
            PlayerGameStat(
                release_id=release.id,
                game_id=game.id,
                player_id=towns.id,
                team_id="NYK",
                minutes=32,
                points=15 + index,
                rebounds=10,
                assists=3,
                turnovers=1,
                three_pointers_made=1,
                three_pointers_attempted=4,
                field_goals_attempted=12,
            )
        )
    await db_session.commit()
    return release, player


@asynccontextmanager
async def towns_stats(runtime):
    engine = create_async_engine(runtime.url)
    try:
        async with async_sessionmaker(engine)() as session, session.begin():
            query = (
                select(PlayerGameStat)
                .join(Player)
                .join(Game, Game.id == PlayerGameStat.game_id)
                .where(Player.full_name == "Karl-Anthony Towns")
            )
            yield session, query
    finally:
        await engine.dispose()


async def scalar_turn(runtime, question: str, draft: str, repair: str):
    from app.tests.support.chat_client import current, message, plan, text_call, token, turn

    await plan(runtime, [text_call(draft), text_call(repair)])
    headers = token()
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=20
    ) as client:
        updates = await turn(client, headers, message(question))
        persisted = await current(client, headers)
    return updates, persisted
