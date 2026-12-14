from __future__ import annotations

import httpx
from app.models.box_score import TeamGameStat
from app.models.game import Game
from app.tests.support.chat_client import current, message, runtime, settled, token, turn
from app.tests.test_chat_measure_set_http import seed_measure_sets
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

__all__ = ["runtime"]


async def test_population_intent_survives_followups(runtime):
    await seed_measure_sets(runtime.url)
    engine = create_async_engine(runtime.url)
    try:
        async with async_sessionmaker(engine)() as db:
            games = list(
                await db.scalars(
                    select(Game)
                    .where(Game.nba_game_id.in_(["analytics-1", "analytics-2", "analytics-3"]))
                    .order_by(Game.game_date)
                )
            )
            for game, turnovers in zip(games, [15, 12, 8], strict=True):
                db.add(
                    TeamGameStat(
                        game_id=game.id,
                        release_id=game.release_id,
                        turnovers=turnovers,
                        team_id=game.home_team_id
                        if game.away_team_id == "NYK"
                        else game.away_team_id,
                        points=game.home_score if game.away_team_id == "NYK" else game.away_score,
                    )
                )
            await db.commit()
    finally:
        await engine.dispose()
    conversations = (
        (
            (
                "What was the Knicks' regular season record with fewer turnovers "
                "than their opponent?",
                ("1 win", "0 losses", "1 game"),
            ),
            ("How about when they had more?", ("0 wins", "1 loss", "1 game")),
        ),
        (
            ("What was the Knicks' biggest loss by points in the regular season?", ("114", "90")),
            (
                "In that game compare the Knicks to the other team on turnovers.",
                ("10 total turnovers", "mia", "8 total turnovers"),
            ),
        ),
        (
            ("How many wins did the Knicks have in the regular season?", ("2",)),
            ("How many of those wins were on the road?", ("0 wins", "1 loss", "1 game")),
        ),
        (
            (
                "How did the Knicks do against Boston in the regular season? "
                "Give their record and points per game on both sides.",
                ("2 wins", "111.5 points per game", "100.0 points allowed per game"),
            ),
        ),
        (
            (
                "How many assists did Brunson have in his last 1 regular season appearance?",
                ("8.0 assists",),
            ),
            (
                "What was his average for assists in the one appearance before that?",
                ("2.0 assists per game",),
            ),
        ),
        (
            ("What was Brunson's best scoring game in the regular season?", ("30", "2026-01-03")),
            ("How many assists and minutes did he have in that game?", ("8", "36", "1 appearance")),
        ),
        (
            (
                "How many regular season games did Brunson have with at least two assists?",
                ("2 of 2",),
            ),
            ("In how many of those did he also score at least 25 points?", ("1 of 2",)),
        ),
        (
            (
                "In how many regular season games did the Knicks make at least 5 free throws "
                "and shoot at least 75 percent from the line?",
                ("1 of 3",),
            ),
            (
                "What was their record in those games compared with the rest of the season?",
                ("1 win", "0 losses", "1 loss"),
            ),
        ),
        (
            (
                "Which month of the regular season did the Knicks average the most team assists?",
                ("2026-01", "22.7 assists per game", "3 games"),
            ),
            (
                "How many games was that based on and what was their full regular season average?",
                ("3 games", "22.7 assists per game"),
            ),
        ),
        (
            (
                "What was the Knicks' regular season record at home versus on the road?",
                ("2 wins", "1 loss"),
            ),
            (
                "Did they score more per game at the venue where they had the better "
                "win percentage?",
                ("111.5 points per game", "90.0 points per game", "100.0%", "0.0%"),
            ),
        ),
        (
            (
                "How many turnovers per game did the Knicks average in their first two "
                "regular season games?",
                ("13.0 turnovers per game",),
            ),
            (
                "How about the last two games? Show both records too.",
                ("11.0 turnovers per game", "2 wins", "1 loss"),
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
                snapshot = settled(await turn(client, headers, message(question, revision)))
                revision = snapshot["revision"]
                reply = snapshot["exchanges"][-1]["reply"]
                if reply["status"] != "complete" or not all(
                    term in reply["text"].lower() for term in expected
                ):
                    failures.append((question, expected, reply["text"]))
                assert await current(client, headers) == snapshot
        assert not failures, "\n".join(map(str, failures))
