"""A shared surname doesn't transfer a nickname or a season of Knicks minutes."""

from app.models.box_score import PlayerGameStat
from app.models.game import Game
from app.models.player import Player
from app.tests.support.chat_client import plan, runtime, state, text_call, token
from app.tests.support.two_seasons import two_seasons
from app.tests.test_chat_fan_journeys import exchange
from app.tests.test_chat_play_state_http import client_for
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

__all__ = ["runtime"]


async def _robinsons(url, *, duncan_team="NYK", absent=False):
    await two_seasons(url)
    engine = create_async_engine(url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            for season in ("2025-26", "2026-27"):
                game = await db.scalar(
                    select(Game)
                    .where(Game.season == season, Game.season_type == "regular")
                    .order_by(Game.id)
                )
                assert game is not None
                for nba_id, name, team, points in (
                    (910000, "Mitchell Robinson", "BOS", 17 if season == "2025-26" else 0),
                    (910001, "Duncan Robinson Jr.", "NYK", 9),
                ):
                    if absent and name == "Mitchell Robinson":
                        continue
                    player = await db.scalar(select(Player).where(Player.full_name == name))
                    if not player:
                        player = Player(nba_player_id=nba_id, full_name=name)
                        db.add(player)
                    player.team_id = team
                    await db.flush()
                    db.add(
                        PlayerGameStat(
                            release_id=game.release_id,
                            game_id=game.id,
                            player_id=player.id,
                            team_id=duncan_team if name.startswith("Duncan") else "NYK",
                            minutes=25 if points else 0,
                            points=points,
                        )
                    )
    finally:
        await engine.dispose()


async def test_current_play_does_not_reassign_an_absent_players_nickname(runtime):
    await _robinsons(runtime.url)
    await plan(runtime, [])
    async with client_for(runtime) as client:
        for name in ("Mitch", "Mitchell Robinson"):
            reply, _ = await exchange(client, token(), f"Draw up a play for {name}.", 0)
            assert "Mitchell Robinson" in reply and "2026-27" in reply
            assert "Brunson" in reply and "?" in reply
    assert not (await state(runtime))["requests"]


async def test_fuzzy_lookup_cannot_replace_an_absent_full_name_with_a_shared_surname(runtime):
    await _robinsons(runtime.url, absent=True)
    await plan(runtime, [])
    async with client_for(runtime) as client:
        for name in ("Mitch", "Mitchell Robinson"):
            reply, _ = await exchange(
                client, token(), f"How many points did {name} score this season?", 0
            )
            assert "Mitchell Robinson" in reply and "Duncan" not in reply
            assert "?" in reply and "9 points" not in reply


async def test_a_corrected_player_name_is_visible_without_restarting_chat(runtime):
    await two_seasons(runtime.url)
    first = "Bridges averages 10.0 points."
    corrected = "Example averages 10.0 points."
    await plan(runtime, [text_call(first), text_call(corrected)])
    async with client_for(runtime) as client:
        assert (await exchange(client, token(), "Is Bridges washed?", 0))[0] == first
        engine = create_async_engine(runtime.url)
        try:
            async with async_sessionmaker(engine)() as db, db.begin():
                player = await db.scalar(select(Player).where(Player.full_name == "Mikal Bridges"))
                assert player
                player.full_name = "Mikal Example"
        finally:
            await engine.dispose()
        assert (await exchange(client, token(), "Is Example washed?", 0))[0] == corrected


async def test_historical_nickname_and_shared_surname_use_that_seasons_minutes(runtime):
    await _robinsons(runtime.url)
    await plan(runtime, [])
    async with client_for(runtime) as client:
        for name in ("Mitch", "Mitchell Robinson", "Robinson"):
            reply, _ = await exchange(
                client,
                token(),
                f"How many points did {name} score in the 2025-26 regular season?",
                0,
            )
            assert "Mitchell Robinson" in reply
            if name == "Robinson":
                assert "Duncan Robinson" in reply and "?" in reply
            else:
                assert "17 points" in reply and "Duncan" not in reply


async def test_knicks_surname_uses_game_team_not_current_player_team(runtime):
    await _robinsons(runtime.url, duncan_team="BOS")
    await plan(runtime, [])
    async with client_for(runtime) as client:
        reply, _ = await exchange(
            client,
            token(),
            "How many points did Robinson score for the Knicks in the 2025-26 regular season?",
            0,
        )
        assert "Mitchell Robinson" in reply and "17 points" in reply
        assert "Duncan" not in reply
