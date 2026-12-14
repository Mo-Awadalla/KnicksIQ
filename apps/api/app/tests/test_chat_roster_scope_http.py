import httpx
import pytest
from app.models.box_score import PlayerGameStat
from app.models.game import Game
from app.models.player import Player
from app.tests.support.chat_client import plan, runtime, token
from app.tests.test_chat_fan_journeys import exchange
from app.tests.test_chat_measure_set_http import seed_measure_sets
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

__all__ = ["runtime"]


@pytest.fixture
async def archive(runtime):
    await seed_measure_sets(runtime.url)
    engine = create_async_engine(runtime.url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            game = (await db.scalars(select(Game).where(Game.nba_game_id == "analytics-1"))).one()
            await db.execute(
                update(PlayerGameStat)
                .where(PlayerGameStat.game_id == game.id, PlayerGameStat.minutes == 32)
                .values(minutes=32.75)
            )
            for i, name in enumerate(["Jaylen Wells", "Other Towns", "Towns-Smith"]):
                player = Player(nba_player_id=99999000 + i, full_name=name, team_id="BOS")
                db.add(player)
                await db.flush()
                db.add(
                    PlayerGameStat(
                        release_id=game.release_id,
                        game_id=game.id,
                        team_id="BOS",
                        player_id=player.id,
                        minutes=30,
                        points=9,
                    )
                )
    finally:
        await engine.dispose()
    await plan(runtime, [])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as c:
        yield c


async def test_adverb_does_not_become_an_opponent_in_a_venue_followup(archive):
    headers = token()
    before, rev = await exchange(
        archive,
        headers,
        "Did Brunson score more per game at home or away in the regular season?",
        0,
    )
    assert "20.0 points" in before and "30.0 points" in before
    after, _ = await exchange(
        archive, headers, "Were his minutes per game different in those splits as well?", rev
    )
    assert "34.0 minutes" in after and "36.0 minutes" in after and "Wells" not in after


async def test_compound_surname_is_not_an_ambiguous_first_name(archive):
    answer, _ = await exchange(
        archive, token(), "What were Towns' rebounds and minutes per game in the regular season?", 0
    )
    assert "Karl-Anthony Towns" in answer
    assert "10.0 rebounds" in answer and "32.2 minutes" in answer


async def test_minutes_leader_retains_fractional_playing_time(archive):
    answer, _ = await exchange(
        archive,
        token(),
        "Who played the most total minutes for the Knicks in the regular season?",
        0,
    )
    assert "Towns" in answer and "96.75 total minutes" in answer


async def test_team_in_the_result_condition_does_not_replace_the_player(archive):
    headers = token()
    await exchange(
        archive, headers, "What were Towns' rebounds and minutes per game in the regular season?", 0
    )
    answer, _ = await exchange(
        archive, headers, "How did both compare in games the Knicks won versus games they lost?", 2
    )
    for label in ("wins", "losses", "minutes per game", "rebounds per game"):
        assert label in answer, answer
    assert answer.count("Karl-Anthony Towns") == 2
