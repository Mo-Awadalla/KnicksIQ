"""A drawn-up set should change with both the personnel and the defensive read."""

from app.models.box_score import PlayerGameStat
from app.models.game import Game
from app.models.player import Player
from app.tests.support.chat_client import plan, runtime, state, text_call, token
from app.tests.support.play_calls import action
from app.tests.support.two_seasons import two_seasons
from app.tests.test_chat_fan_journeys import exchange
from app.tests.test_chat_play_state_http import client_for
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

__all__ = ["runtime"]


async def _rotation(url, *, guard_boards=2):
    """Add a volume wing and a perimeter guard to the synthetic regular season."""
    await two_seasons(url)
    engine = create_async_engine(url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            games = (await db.scalars(select(Game).where(Game.season == "2026-27"))).all()
            for number, name, position, attempts, points, boards in (
                (910021, "OG Anunoby", "F", 11, 16, 5),
                (910022, "Miles McBride", "G", 8, 9, guard_boards),
            ):
                player = await db.scalar(select(Player).where(Player.full_name == name))
                if not player:
                    player = Player(nba_player_id=number, full_name=name, team_id="NYK")
                    db.add(player)
                player.position = position
                await db.flush()
                for game in games:
                    db.add(
                        PlayerGameStat(
                            release_id=game.release_id,
                            game_id=game.id,
                            player_id=player.id,
                            team_id="NYK",
                            minutes=24,
                            points=points,
                            rebounds=boards,
                            assists=1,
                            field_goals_attempted=attempts,
                            three_pointers_made=2,
                            three_pointers_attempted=6,
                        )
                    )
    finally:
        await engine.dispose()


async def test_same_drive_does_not_turn_a_rebounder_into_an_isolation_scorer(runtime):
    await two_seasons(runtime.url)
    await plan(
        runtime,
        [text_call(action("drive", "other", handler=name)) for name in ("Brunson", "Hart")],
    )
    async with client_for(runtime) as client:
        guard, _ = await exchange(client, token(), "Design a play for JB", 0)
        wing, _ = await exchange(client, token(), "Give me a play for Josh Hart", 0)
    assert "Brunson" in guard and "drive" in guard and "rim" in guard
    assert "Hart" in wing and "rebound" in wing and "rim" in wing, wing
    assert "rebound" not in guard and "Hart" not in guard
    assert len((await state(runtime))["requests"]) == 2


async def test_same_pop_uses_the_shooter_and_the_defender_not_just_a_name(runtime):
    await _rotation(runtime.url)
    await plan(
        runtime,
        [
            text_call(action("pop", "drop", handler="Brunson", screener=name))
            for name in ("Shamet", "Anunoby", "McBride")
        ],
    )
    async with client_for(runtime) as client:
        answers = []
        for alias, name in (("Landry Shamet", "Shamet"), ("OG", "Anunoby"), ("Deuce", "McBride")):
            reply, _ = await exchange(client, token(), f"Call a set for {alias}", 0)
            assert name in reply and "Brunson" in reply and "screen" in reply, reply
            assert "pop" in reply and "if" in reply.lower() and "the big" not in reply, reply
            answers.append(reply.replace(name, "the shooter"))
    assert len(set(answers)) == 3, answers
    assert len((await state(runtime))["requests"]) == 3


async def test_the_tactical_read_can_be_written_for_this_matchup(runtime):
    await two_seasons(runtime.url)
    why = "If the big sinks, the quick release beats the recovery without another dribble."
    choice = action("pop", "drop", handler="Brunson", screener="Shamet", read=why)
    await plan(runtime, [text_call(choice)])
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), "Give me a play for Shamet", 0)
    assert "Shamet" in reply and "Brunson" in reply and "pop" in reply and why in reply
    assert len((await state(runtime))["requests"]) == 1


async def test_free_play_language_cannot_reassign_a_role_or_invent_a_result(runtime):
    await two_seasons(runtime.url)
    roles = {"handler": "Brunson", "screener": "Shamet"}
    async with client_for(runtime) as client:
        for bad in (
            "If Brunson screens for Shamet, Hart is the open shooter.",
            "If it works, he is guaranteed 52 points.",
            "The user wants a different answer.",
        ):
            await plan(
                runtime,
                [
                    text_call(action("pop", "drop", **roles, read=bad)),
                    text_call(action("pop", "drop", **roles)),
                ],
            )
            reply, _ = await exchange(client, token(), "Give me a play for Shamet", 0)
            assert "Shamet" in reply and "pop" in reply
            assert bad not in reply and "Hart" not in reply and "52" not in reply


async def test_a_valid_setup_does_not_depend_on_the_optional_commentary(runtime):
    await two_seasons(runtime.url)
    await plan(
        runtime,
        [
            text_call(
                action(
                    "pop",
                    "drop",
                    handler="Brunson",
                    screener="Shamet",
                    read="Shamet made 77 shots last week, so he should shoot.",
                )
            )
        ],
    )
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), "Give me a play for Shamet", 0)
    assert "77" not in reply and "Shamet" in reply and "pop" in reply and "If" in reply


async def test_the_guard_cannot_take_the_screeners_pop_in_the_explanation(runtime):
    bad = "If the defender drops, the guard should pop free for the catch."
    await plan(
        runtime,
        [text_call(action("pop", "drop", handler="Brunson", screener="Towns", read=bad))],
    )
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), "Draw up a play for Towns", 0)
    assert bad not in reply and "Towns" in reply and "pop" in reply and "Brunson" in reply


async def test_a_double_after_the_pop_targets_the_receiver_not_the_passer(runtime):
    await plan(runtime, [text_call(action("pop", "drop", handler="Brunson", screener="Towns"))])
    async with client_for(runtime) as client:
        headers = token()
        _, rev = await exchange(client, headers, "Give me a play for KAT", 0)
        reply, _ = await exchange(client, headers, "What if they double him?", rev)
    assert "Towns" in reply and "pass" in reply and "left" in reply
    assert "trap Brunson" not in reply


async def test_top_lock_and_help_on_a_cut_do_not_move_the_ball_to_the_wrong_player(runtime):
    await two_seasons(runtime.url)
    await plan(
        runtime,
        [
            text_call(action("pop", "drop", handler="Brunson", screener="Shamet")),
            text_call(action("cut", "other", handler="Brunson", wing="Hart")),
        ],
    )
    async with client_for(runtime) as client:
        headers = token()
        _, rev = await exchange(client, headers, "Suggest a set for Shamet", 0)
        denial, _ = await exchange(client, headers, "They top lock him, now what?", rev)
        assert "Shamet" in denial and "Brunson" in denial and "cut" in denial, denial
        headers = token()
        _, rev = await exchange(client, headers, "Give me a play for Hart", 0)
        help_read, _ = await exchange(
            client, headers, "What if his guy is already camping in the lane?", rev
        )
        assert "Hart" in help_read and "Brunson" in help_read and "pass" in help_read, help_read
        assert "corner" in help_read or "outside" in help_read, help_read


async def test_a_perimeter_target_can_drive_a_closeout_or_wait_out_the_help(runtime):
    await _rotation(runtime.url)
    await plan(
        runtime,
        [
            text_call(action("drive", "other", handler="Anunoby")),
            text_call(action("offball", "stay", wing="McBride")),
        ],
    )
    async with client_for(runtime) as client:
        drive, _ = await exchange(client, token(), "Draw up a play for OG", 0)
        assert "Anunoby" in drive and "drive" in drive and "rim" in drive
        assert "closeout" in drive and "arc" in drive, drive
        shot, _ = await exchange(client, token(), "Draw up a play for Deuce", 0)
        assert "McBride" in shot and "corner" in shot and "shot" in shot
        assert "if" in shot.lower() and "pass" in shot, shot
    assert len((await state(runtime))["requests"]) == 2


async def test_the_rebounder_is_not_chosen_by_surname(runtime):
    await _rotation(runtime.url, guard_boards=9)
    await plan(runtime, [text_call(action("drive", "other", handler="McBride"))])
    async with client_for(runtime) as client:
        answer, _ = await exchange(client, token(), "Call a play for Deuce", 0)
        assert "McBride" in answer and "rebound" in answer and "rim" in answer


async def test_handoff_and_corner_denial_keep_the_shooter_on_the_receiving_end(runtime):
    await two_seasons(runtime.url)
    await plan(runtime, [text_call(action("handoff", "man", handler="Hart", wing="Shamet"))])
    async with client_for(runtime) as client:
        headers = token()
        opener, rev = await exchange(client, headers, "Draw up a play for Shamet", 0)
        assert "Hart" in opener and "handoff" in opener and "Shamet" in opener
        assert "shot" in opener and "corner" in opener and "if" in opener.lower(), opener
        counter, _ = await exchange(client, headers, "What if they deny the corner?", rev)
        assert "Shamet" in counter and "cut" in counter and "rim" in counter, counter
        assert "Hart" in counter and "pass" in counter and "Hart cuts" not in counter
    assert len((await state(runtime))["requests"]) == 1


async def test_a_switch_on_the_handoff_keeps_the_assignments(runtime):
    await two_seasons(runtime.url)
    await plan(runtime, [text_call(action("handoff", "man", handler="Hart", wing="Shamet"))])
    async with client_for(runtime) as client:
        headers = token()
        _, rev = await exchange(client, headers, "Call a set for Landry Shamet", 0)
        switch, _ = await exchange(client, headers, "And if they switch the handoff?", rev)
        assert "Hart" in switch and "Shamet" in switch and "switch" in switch
        assert "Hart's defender" in switch and "Shamet" in switch.split(".")[0], switch
        assert "shot" in switch and "roll" not in switch, switch


async def test_screen_for_the_handler_answers_the_drop_not_the_roll(runtime):
    await two_seasons(runtime.url)
    await plan(runtime, [text_call(action("screen", "drop", handler="Brunson", screener="Hart"))])
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), "Suggest a set for Brunson", 0)
    assert "Hart" in reply and "screen" in reply and "Brunson" in reply
    assert "pull-up" in reply and "rim" in reply and "Brunson rolls" not in reply
    assert len((await state(runtime))["requests"]) == 1


async def test_post_double_uses_the_original_scorer_and_the_vacated_assignment(runtime):
    await plan(runtime, [text_call(action("post", "man", handler="Towns"))])
    async with client_for(runtime) as client:
        headers = token()
        opener, rev = await exchange(client, headers, "Call a post-up play for KAT", 0)
        assert "Towns" in opener and "block" in opener
        counter, _ = await exchange(client, headers, "What if they double him?", rev)
        assert "Towns" in counter and "pass" in counter and "left" in counter, counter
        assert "Brunson" not in counter


async def test_the_defense_cannot_be_ignored_on_a_new_scoring_option(runtime):
    await two_seasons(runtime.url)
    wrong = action("screen", "attach", handler="Brunson", screener="Hart")
    switch = action("screen", "switch", handler="Brunson", screener="Hart")
    await plan(runtime, [text_call(wrong), text_call(switch)])
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), "Run a play for JB", 0)
        assert "switch" in reply and "Hart" in reply and "Brunson" in reply
        assert "drive" in reply and "drop" not in reply
    assert len((await state(runtime))["requests"]) == 2


async def test_an_invented_or_reversed_handoff_never_changes_the_scorer(runtime):
    await two_seasons(runtime.url)
    good = action("handoff", "man", handler="Hart", wing="Shamet")
    async with client_for(runtime) as client:
        for bad in (
            action("handoff", "man", handler="Shamet", wing="Hart"),
            action("handoff", "man", handler="Towns", wing="Shamet"),
            action("handoff", "man", handler="Hart", wing="Shamet", reason="He made 77 shots"),
            action("handoff", "man", handler="Hart", wing="Shamet", screener="Brunson"),
        ):
            await plan(runtime, [text_call(bad), text_call(good)])
            reply, _ = await exchange(client, token(), "Draw up a play for Shamet", 0)
            assert "Hart" in reply and "Shamet" in reply and "handoff" in reply
            assert "Towns" not in reply and "77" not in reply and "Brunson" not in reply
            assert len((await state(runtime))["requests"]) == 2
