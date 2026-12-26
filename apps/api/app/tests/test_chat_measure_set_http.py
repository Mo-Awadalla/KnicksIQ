from __future__ import annotations

from datetime import date

import httpx
from app.models.box_score import PlayerGameStat, TeamGameStat
from app.models.game import Game
from app.tests.support.chat_client import current, message, runtime, settled, token, turn
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

__all__ = ["runtime"]


async def seed_measure_sets(url):
    engine = create_async_engine(url)
    try:
        async with async_sessionmaker(engine)() as db:
            statement = select(Game).where(Game.nba_game_id.like("analytics-%"))
            games = list((await db.scalars(statement.order_by(Game.game_date))).all())
            first, dnp, last = games
            last.away_team_id, last.home_team_id = "NYK", "MIA"
            last.away_score, last.home_score = 90, 114
            source = list(
                (
                    await db.scalars(
                        select(PlayerGameStat).where(PlayerGameStat.release_id == first.release_id)
                    )
                ).all()
            )
            brunson = next(row.player_id for row in source if row.points == 20)
            by_game = {game.id: game for game in games}
            for row in source:
                game = by_game[row.game_id]
                if row.player_id == brunson:
                    row.assists = {first.id: 2, dnp.id: 0, last.id: 8}[row.game_id]
                    row.turnovers = 1
                else:
                    row.offensive_rebounds, row.defensive_rebounds = 3, 7
                    row.field_goals_made = 3 if game is last else 6
                    row.field_goals_attempted = 6 if game is last else 12
                    row.free_throws_made = 1
                    row.free_throws_attempted = 2 if game is last else 1
            playoff = Game(
                release_id=first.release_id,
                nba_game_id="analytics-playoff",
                season="2025-26",
                game_date=date(2026, 5, 1),
                home_team_id="NYK",
                away_team_id="BOS",
                home_score=123,
                away_score=109,
                status="final",
                season_type="playoffs",
                source_name="test",
                source_game_id="analytics-playoff",
            )
            db.add(playoff)
            await db.flush()
            db.add(
                PlayerGameStat(
                    release_id=first.release_id,
                    game_id=playoff.id,
                    player_id=brunson,
                    team_id="NYK",
                    minutes=39,
                    points=35,
                    assists=9,
                    turnovers=4,
                )
            )
            for game, makes, attempts, assists, turnovers in (
                (first, 18, 20, 22, 14),
                (dnp, 1, 2, 30, 12),
                (last, 5, 10, 16, 10),
            ):
                db.add(
                    TeamGameStat(
                        release_id=first.release_id,
                        game_id=game.id,
                        team_id="NYK",
                        points=game.away_score if game is last else game.home_score,
                        free_throws_made=makes,
                        free_throws_attempted=attempts,
                        assists=assists,
                        turnovers=turnovers,
                    )
                )
            await db.commit()
    finally:
        await engine.dispose()


async def test_same_measure_and_population_through_public_chat(runtime):
    await seed_measure_sets(runtime.url)
    conversations = (
        (
            (
                "How many games has Brunson played in the regular season?",
                ("brunson", "2 appearances"),
            ),
            ("And Towns?", ("towns", "3 appearances")),
        ),
        (
            (
                "What did Brunson average in points and assists in the regular season?",
                ("25.0 points per game", "5.0 assists per game", "2 appearances"),
            ),
            (
                "How did those averages change in the playoffs?",
                ("35.0 points per game", "9.0 assists per game", "1 appearance"),
            ),
            (
                "And what were his totals in those stats?",
                ("35 total points", "9 total assists", "playoffs"),
            ),
            (
                "How did those totals compare with his full regular season?",
                ("50 total points", "10 total assists", "2 appearances", "regular season"),
            ),
        ),
        (
            (
                "What were Towns' regular-season field-goal and free-throw percentages?",
                ("50.0%", "75.0%", "15 of 30", "3 of 4"),
            ),
            ("Show the makes and attempts behind each percentage.", ("15 of 30", "3 of 4")),
        ),
        (
            (
                "Compare the Knicks' assists per game in wins versus losses in the regular season.",
                ("wins", "26.0 assists per game", "losses", "16.0 assists per game"),
            ),
            (
                "What about turnovers in those same two groups?",
                ("wins", "13.0 turnovers per game", "losses", "10.0 turnovers per game"),
            ),
        ),
        (
            (
                "How many free throws did the Knicks make and attempt in the regular season, "
                "and what percentage was that?",
                ("24 of 32", "75.0%", "3 games"),
            ),
            (
                "Was the team better from the line at home or away?",
                ("86.4%", "19 of 22", "50.0%", "5 of 10", "home", "away"),
            ),
        ),
        (
            (
                "What was our regular-season record against Boston?",
                ("2 wins", "0 losses"),
            ),
            (
                "What did Brunson average in points against them in those games?",
                ("20.0", "points", "bos"),
            ),
            (
                "And what did Towns average in points and assists?",
                ("17.0 points per game", "3.0 assists per game", "3 appearances"),
            ),
        ),
        (
            (
                "How many regular-season games did Brunson score at least 30 points in?",
                ("1 of", "at least 30 points"),
            ),
            ("What was our win-loss record in those games?", ("0 wins", "1 loss")),
            (
                "What did he average in assists in those same games?",
                ("8.0 assists per game", "at least 30 points", "1 appearance"),
            ),
        ),
        (
            (
                "How many regular-season games did Brunson score at least 40 points in?",
                ("0 of", "at least 40 points"),
            ),
            (
                "What did he average in assists in those games?",
                ("no observed appearances", "at least 40 points"),
            ),
        ),
        (
            (
                "In the regular season, compare Knicks assists per game at home and away "
                "in wins versus losses.",
                (
                    "home in wins",
                    "26.0 assists per game",
                    "away in losses",
                    "16.0 assists per game",
                    "home in losses",
                    "away in wins",
                    "no observed games",
                ),
            ),
            (
                "Show me turnovers in those same groups.",
                (
                    "home in wins",
                    "13.0 turnovers per game",
                    "away in losses",
                    "10.0 turnovers per game",
                ),
            ),
        ),
        (
            (
                "Who played the most total minutes for the Knicks in the regular season?",
                ("karl-anthony towns", "96 total minutes", "3 appearances"),
            ),
            (
                "How does that compare with who led in minutes per game?",
                ("karl-anthony towns", "jalen brunson", "35.0 minutes per game", "2 appearances"),
            ),
        ),
        (
            (
                "How did Brunson and Towns shoot from three in the regular season?",
                ("jalen brunson", "no attempts", "karl-anthony towns", "25.0%"),
            ),
        ),
        (
            (
                "Compare the Knicks' home and away records in the regular season.",
                ("2 wins and 0 losses", "0 wins and 1 loss"),
            ),
            (
                "Were we scoring more points per game at home too?",
                ("111.5 points per game", "90.0 points per game"),
            ),
        ),
        (
            (
                "Compare the Knicks' regular-season record with the playoff record.",
                ("2 wins", "1 loss", "1 win", "0 losses"),
            ),
            (
                "How did our points per game compare between those two parts of the season?",
                ("104.3 points per game", "123.0 points per game"),
            ),
        ),
        (
            (
                "Compare rebounds per game and games played for Brunson and Towns "
                "in the regular season.",
                (
                    "jalen brunson",
                    "karl-anthony towns",
                    "10.0 rebounds per game",
                    "3 appearances",
                    "2 appearances",
                ),
            ),
            (
                "Can you split their rebounds into offensive and defensive boards too?",
                (
                    "jalen brunson",
                    "karl-anthony towns",
                    "3.0 offensive rebounds",
                    "7.0 defensive rebounds",
                ),
            ),
        ),
    )
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=20
    ) as client:
        failures = []
        for conversation in conversations:
            headers = token()
            revision = 0
            for question, expected in conversation:
                updates = await turn(client, headers, message(question, revision))
                snapshot = settled(updates)
                revision = snapshot["revision"]
                reply = snapshot["exchanges"][-1]["reply"]["text"].lower()
                missing = [value for value in expected if value not in reply]
                if missing:
                    failures.append((question, missing, reply))
                assert await current(client, headers) == snapshot
        assert not failures, "\n".join(map(str, failures))
