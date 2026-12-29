"""Published games with known box scores for chat and archive checks."""

from __future__ import annotations

from datetime import UTC, date, datetime

from app.models.box_score import PlayerGameStat, TeamGameStat
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.models.game_event import GameEvent
from app.models.player import Player
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


async def seed_release_stats(db_session) -> None:
    """Three regular-season wins over Boston. Brunson sat out the second."""
    release = DatasetRelease(
        version="analytics-test",
        season="2025-26",
        source="test",
        manifest_sha256="a" * 64,
        validation_passed=True,
        status="active",
        activated_at=datetime.now(UTC),
    )
    db_session.add(release)
    await db_session.flush()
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
    await add_team_boxes(db_session)
    await db_session.commit()


async def add_team_boxes(db) -> None:
    """Give both sides of every published game a team box that agrees with its final score."""
    boxed = select(TeamGameStat.game_id)
    games = await db.scalars(
        select(Game).where(Game.release_id.is_not(None), Game.id.not_in(boxed)).order_by(Game.id)
    )
    for number, game in enumerate(games.all()):
        for side, team, points in (
            (0, game.home_team_id, game.home_score),
            (1, game.away_team_id, game.away_score),
        ):
            db.add(
                TeamGameStat(
                    release_id=game.release_id,
                    game_id=game.id,
                    team_id=team,
                    points=points,
                    offensive_rebounds=9 + side + number % 3,
                    defensive_rebounds=31 + number % 5,
                    rebounds=40 + side + number % 3 + number % 5,
                    assists=24 - side + number % 4,
                    turnovers=11 + 2 * side + number % 2,
                    field_goals_made=points // 2 - 12,
                    field_goals_attempted=88 + side,
                    three_pointers_made=12 - side + number % 3,
                    three_pointers_attempted=36 + number % 4,
                )
            )
    await db.flush()


async def february_games(url: str) -> None:
    """Add ten regular-season games, two playoff games and one described play for Brunson."""
    engine = create_async_engine(url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            first = (await db.scalars(select(Game).where(Game.nba_game_id == "analytics-1"))).one()
            player = (
                await db.scalars(select(Player).where(Player.full_name == "Jalen Brunson"))
            ).one()
            db.add(
                GameEvent(
                    game_id=first.id,
                    sequence=1,
                    period=1,
                    clock="08:22",
                    team_id="NYK",
                    player_id=player.id,
                    event_type="made_shot",
                    description="Brunson driving layup",
                    home_score=9,
                    away_score=8,
                )
            )
            for day, phase, points, minutes, threes in [
                *((day, "regular", 25, 36, 6) for day in range(8, 13)),
                *((day, "regular", 20, 24, 4) for day in range(20, 25)),
                (26, "playoffs", 18, 30, 3),
                (27, "playoffs", 22, 30, 3),
            ]:
                game = Game(
                    release_id=first.release_id,
                    nba_game_id=f"fan-{day}",
                    season=first.season,
                    game_date=date(2026, 2, day),
                    home_team_id="NYK",
                    away_team_id="BOS",
                    home_score=110,
                    away_score=95 if day < 20 else 120,
                    status="final",
                    season_type=phase,
                )
                db.add(game)
                await db.flush()
                db.add(
                    PlayerGameStat(
                        release_id=first.release_id,
                        game_id=game.id,
                        player_id=player.id,
                        team_id="NYK",
                        minutes=minutes,
                        points=points,
                        assists=7,
                        rebounds=8 if day < 20 else 4,
                        field_goals_attempted=2 * threes,
                        three_pointers_attempted=threes,
                        three_pointers_made=threes // 2,
                    )
                )
            await add_team_boxes(db)
    finally:
        await engine.dispose()
