"""Two Knicks seasons with known answers.

2026-27: 9-11, 1-7 in close games, 8-4 in games decided by ten or more.
2025-26: 15-5, 6-2 in close games, 9-0 in games decided by ten or more.
"""

from datetime import UTC, date, datetime, timedelta

from app.models.box_score import PlayerGameStat
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.models.player import Player
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

NAMES = ("Jalen Brunson", "Mikal Bridges", "Josh Hart", "Landry Shamet")
# Per game: minutes, points, threes made, threes taken, rebounds.
THIS_SEASON = ((35, 26, 3, 8, 3), (28, 10, 1, 4, 4), (31, 8, 1, 5, 7), (28, 12, 2, 5, 2))
LAST_SEASON = ((35, 26, 3, 8, 3), (33, 14, 2, 5, 4), (30, 13, 2, 5, 7), (23, 9, 1, 5, 2))


async def two_seasons(url):
    engine = create_async_engine(url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            before = (
                await db.scalars(select(DatasetRelease).where(DatasetRelease.status == "active"))
            ).one()
            await db.execute(update(Game).values(season_type="playoffs"))
            before.status = "superseded"
            await db.flush()
            now = DatasetRelease(
                version="talk-2026-27",
                season="2026-27",
                source="test",
                manifest_sha256="7" * 64,
                validation_passed=True,
                status="active",
                activated_at=datetime.now(UTC),
            )
            db.add(now)
            players = []
            for number, name in enumerate(NAMES):
                player = await db.scalar(select(Player).where(Player.full_name == name))
                if not player:
                    player = Player(nba_player_id=900000 + number, full_name=name, team_id="NYK")
                    db.add(player)
                players.append(player)
            await db.flush()
            for release, start, lines, margins in (
                (now, date(2026, 10, 22), THIS_SEASON, [12] * 8 + [3] + [-3] * 7 + [-12] * 4),
                (
                    before,
                    date(2025, 10, 22),
                    LAST_SEASON,
                    [12] * 9 + [3] * 6 + [-3] * 2 + [-12] * 3,
                ),
            ):
                for index, margin in enumerate(margins):
                    game = Game(
                        release_id=release.id,
                        nba_game_id=f"talk-{release.id}-{index}",
                        season=release.season,
                        game_date=start + timedelta(days=2 * index),
                        home_team_id="NYK",
                        away_team_id="BOS",
                        home_score=110 + margin,
                        away_score=110,
                        status="final",
                        season_type="regular",
                    )
                    db.add(game)
                    await db.flush()
                    for player, line in zip(players, lines, strict=True):
                        minutes, points, made, taken, rebounds = line
                        db.add(
                            PlayerGameStat(
                                release_id=release.id,
                                game_id=game.id,
                                player_id=player.id,
                                team_id="NYK",
                                starter=player.full_name != "Landry Shamet" or index < 5,
                                minutes=minutes,
                                points=points,
                                rebounds=rebounds,
                                assists=2,
                                field_goals_attempted=points,
                                three_pointers_made=made,
                                three_pointers_attempted=taken,
                                free_throws_attempted=0,
                                plus_minus=1,
                            )
                        )
    finally:
        await engine.dispose()
