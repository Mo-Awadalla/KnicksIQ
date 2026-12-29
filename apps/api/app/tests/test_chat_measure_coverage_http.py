"""A scoped observation is not necessarily eligible for a comparison."""

from datetime import date

import httpx
import pytest
from app.models.box_score import PeriodScore, PlayerGameStat, TeamGameStat
from app.models.game import Game
from app.models.player import Player
from app.tests.support.chat_client import runtime, state, token
from app.tests.test_chat_fan_journeys import exchange
from app.tests.test_chat_measure_set_http import seed_measure_sets
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

__all__ = ["runtime"]


@pytest.fixture
async def ask(runtime):
    await seed_measure_sets(runtime.url)
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:

        async def send(question):
            reply, _ = await exchange(client, token(), question, 0)
            return reply

        yield send
    assert not (await state(runtime))["requests"]


async def change(runtime, *statements):
    engine = create_async_engine(runtime.url)
    try:
        async with engine.begin() as db:
            for statement in statements:
                await db.execute(statement)
    finally:
        await engine.dispose()


async def test_partial_home_box_cannot_decide_split_or_month(runtime, ask):
    await change(
        runtime,
        delete(TeamGameStat).where(TeamGameStat.assists == 30),
        update(Game).where(Game.away_team_id == "NYK").values(game_date=date(2026, 2, 1)),
    )
    score = await ask("Did the Knicks average more points per game at home than away this season?")
    assert score.startswith("Yes") and "21.5 points per game" in score, score
    gap = await ask("Did the Knicks average more assists per game at home than away this season?")
    month = await ask("Which month had the most total assists for the Knicks this season?")
    assert "enough data" in gap and "higher by" not in gap, gap
    assert "22.0 assists per game across 1 game" in gap and "2 games" in gap, gap
    assert "enough data" in month and "2026-01" in month, month
    trend = await ask(
        "Compare Knicks assists per game in the last two games with the preceding one game."
    )
    assert "16.0 assists per game across 1 game" in trend and "22.0 assists" in trend, trend
    assert "lower" not in trend and "higher" not in trend, trend


async def test_unknown_participation_cannot_decide_a_rank(runtime, ask):
    question = "Rank Brunson and Towns by points per game this season, highest to lowest."
    known = await ask(question)
    assert "Highest to lowest" in known and "25.0 (2 appearances)" in known, known
    best = "What was Brunson's best scoring game in the regular season?"
    assert "2026-01-03" in await ask(best)
    await change(runtime, delete(PlayerGameStat).where(PlayerGameStat.minutes == 0))
    ranked = await ask(question)
    leader = await ask("Who played the most total minutes for the Knicks in the regular season?")
    assert "enough data" in ranked and "missing" in ranked.lower(), ranked
    assert "Highest to lowest" not in ranked and "2 appearances" in ranked, ranked
    assert "missing" in leader.lower() and "led the Knicks" not in leader, leader
    game = await ask(best)
    assert "enough data" in game and "missing" in game.lower(), game


async def test_reconciled_playing_time_distinguishes_a_missing_row_from_a_dnp(runtime, ask):
    question = "Rank Brunson and Towns by points per game this season, highest to lowest."
    engine = create_async_engine(runtime.url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db, db.begin():
            game = (await db.scalars(select(Game).where(Game.nba_game_id == "analytics-2"))).one()
            await db.execute(delete(PlayerGameStat).where(PlayerGameStat.game_id == game.id))
            teammates = (
                await db.scalars(
                    select(Player.id)
                    .where(Player.full_name.not_in(["Jalen Brunson", "Karl-Anthony Towns"]))
                    .limit(4)
                )
            ).all()
            towns = (
                await db.scalars(select(Player.id).where(Player.full_name == "Karl-Anthony Towns"))
            ).one()
            for pid, points in zip([towns, *teammates], [17, 25, 30, 20, 20], strict=True):
                db.add(
                    PlayerGameStat(
                        release_id=game.release_id,
                        game_id=game.id,
                        player_id=pid,
                        team_id="NYK",
                        points=points,
                        starter=True,
                        minutes=48,
                        plus_minus=12,
                    )
                )
            for period in range(1, 5):
                db.add(
                    PeriodScore(
                        release_id=game.release_id,
                        game_id=game.id,
                        team_id="NYK",
                        period=period,
                        points=28,
                    )
                )
        ranked = await ask(question)
        assert "Highest to lowest" in ranked and "25.0 (2 appearances)" in ranked, ranked
        # The same point totals cannot establish complete participation in overtime.
        async with async_sessionmaker(engine)() as db, db.begin():
            db.add(
                PeriodScore(
                    release_id=game.release_id,
                    game_id=game.id,
                    team_id="NYK",
                    period=5,
                    points=0,
                )
            )
        assert "enough data" in await ask(question)
    finally:
        await engine.dispose()


async def test_scheduled_game_is_not_a_missing_box_or_an_appearance(runtime, ask):
    await change(
        runtime,
        update(Game)
        .where(Game.season_type == "playoffs")
        .values(status="scheduled", season_type="regular"),
    )
    leader = await ask("Who played the most total minutes for the Knicks in the regular season?")
    assert "Towns" in leader and "96 total minutes" in leader, leader
    recent = await ask("What did the Knicks average in points and assists in the last two games?")
    assert "101.0 points per game" in recent and "23.0 assists per game" in recent, recent


async def test_observed_zero_and_no_attempts_are_distinct(runtime, ask):
    question = "Did the Knicks have a higher free throw percentage at home than away this season?"
    away = update(TeamGameStat).where(TeamGameStat.assists == 16)
    await change(runtime, away.values(free_throws_made=0))
    zero = await ask(question)
    assert zero.startswith("Yes") and "0 of 10" in zero and "86.4 percentage points" in zero, zero
    await change(runtime, away.values(free_throws_attempted=0))
    undefined = await ask(question)
    assert "no attempts" in undefined and "enough data" in undefined, undefined
