"""Tactical reads must keep the roles that make the fan's question matter."""

import httpx
import pytest
from app.tests.support.chat_client import plan, runtime, text_call, token
from app.tests.support.play_calls import action
from app.tests.test_chat_fan_journeys import exchange

__all__ = ["runtime"]


def connect(runtime):
    return httpx.AsyncClient(base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"})


@pytest.mark.parametrize(
    ("primary", "screener_defender", "question"),
    [
        (
            "Towns",
            "Brunson",
            "Does your pick change if they keep screening with whoever Brunson is guarding?",
        ),
        ("Brunson", "Towns", "What if they wave up Towns's new man instead?"),
    ],
)
async def test_matchup_hunt_keeps_the_ball_and_screener_defenders_distinct(
    runtime, primary, screener_defender, question
):
    async with connect(runtime) as client:
        headers = token()
        await plan(runtime, [text_call(action("defend", "man", defender=primary))])
        _, rev = await exchange(client, headers, f"Should {primary} guard their lead guard?", 0)
        await plan(
            runtime,
            [text_call(action("defend", "switch", defender=primary, helper=screener_defender))],
        )
        answer, _ = await exchange(client, headers, question, rev)
    assert primary in answer.split(".")[0] and "keep" in answer.split(".")[0].lower()
    assert primary in next(part for part in answer.split(".") if "over the screen" in part)
    assert screener_defender in next(part for part in answer.split(".") if "recover" in part)
    assert "roll" in answer.lower() and "Switching means" not in answer


async def test_changed_primary_assignment_is_not_an_at_screen_switch(runtime):
    async with connect(runtime) as client:
        headers = token()
        move = text_call("I'd move Brunson onto the guard if we can cover the wing.")
        await plan(runtime, [move])
        first, rev = await exchange(
            client,
            headers,
            "Would you move Brunson onto their hot lead guard or keep him on the wing?",
            0,
        )
        assert "guard" in first and "wing" in first
        switch = text_call(action("defend", "switch", defender="Brunson", helper="Towns"))
        await plan(runtime, [switch])
        answer, rev = await exchange(
            client,
            headers,
            "Would you still make the switch if their wing keeps making "
            "the pass on the short roll?",
            rev,
        )
        lead = answer.split(".")[0]
        assert "Brunson" in lead and "wing" in lead and "Switching means" not in answer
        await plan(runtime, [switch])
        answer, _ = await exchange(
            client,
            headers,
            "Would you still move him if their wing never gets the ball on the short roll?",
            rev,
        )
    assert "guard" in answer.split(".")[0] and "Brunson" in answer


async def test_named_off_ball_screen_keeps_the_requested_shooter(runtime):
    await plan(runtime, [text_call(action("roll", "other", handler="Brunson", screener="Towns"))])
    async with connect(runtime) as client:
        headers = token()
        reply, rev = await exchange(client, headers, "Get KAT a shot off a screen from Brunson", 0)
        assert "Brunson screen for Towns" in reply and "catch" in reply
        answer, _ = await exchange(client, headers, "If they switch do we still do it?", rev)
        assert "Towns" in answer and "Brunson" in answer and "switch" in answer


async def test_denying_an_off_ball_catch_opens_a_backdoor_not_an_on_ball_roll(runtime):
    on_ball = text_call(action("roll", "other", handler="Brunson", screener="Towns"))
    async with connect(runtime) as client:
        headers = token()
        await plan(runtime, [on_ball])
        initial, rev = await exchange(
            client,
            headers,
            "Why not run Brunson off a screen so he gets a catch on the move?",
            0,
        )
        assert "catch" in initial.lower() and "pass" in initial.lower()
        await plan(runtime, [on_ball])
        answer, rev = await exchange(
            client,
            headers,
            "If his defender jumps above the screen to deny the catch, where is the opening?",
            rev,
        )
        assert "Brunson" in answer and "backdoor" in answer.lower() and "pass" in answer.lower()
        assert "Brunson can pass" not in answer
        await plan(runtime, [on_ball])
        answer, _ = await exchange(
            client, headers, "And if the defender trails him around the screen?", rev
        )
    assert "catch" in answer and "chasing" in answer and "backdoor" not in answer


async def test_rejecting_a_pick_can_still_open_a_pass_to_the_screener(runtime):
    call = text_call(action("screen", "other", handler="Brunson", screener="Towns"))
    async with connect(runtime) as client:
        headers = token()
        await plan(runtime, [call])
        first, rev = await exchange(
            client,
            headers,
            "Towns sets the screen for Brunson, but Brunson turns it down and drives away "
            "from the pick. What does that buy us?",
            0,
        )
        assert "Brunson" in first and ("away" in first or "opposite" in first)
        await plan(runtime, [call])
        answer, rev = await exchange(client, headers, "Can Towns get a good shot off that?", rev)
        assert "Towns" in answer and "pass" in answer and "if" in answer.lower()
        assert "uses the screen" not in answer and "roll toward the rim" not in answer.split(".")[0]
        use_it = text_call(action("screen", "drop", handler="Brunson", screener="Towns"))
        await plan(runtime, [use_it])
        answer, _ = await exchange(
            client, headers, "What if Brunson uses the screen instead and their big drops?", rev
        )
    assert "pull-up" in answer and "roll" in answer and "away" not in answer


async def test_unnamed_screen_rejection_does_not_pick_the_screener_for_the_fan(runtime):
    call = text_call(action("screen", "other", handler="Towns", screener="Brunson"))
    async with connect(runtime) as client:
        headers = token()
        await plan(runtime, [call])
        first, rev = await exchange(
            client,
            headers,
            "What's the point of setting a screen if the ball handler never uses it?",
            0,
        )
        assert "Brunson" not in first and "Towns" not in first
        await plan(runtime, [call])
        answer, _ = await exchange(
            client, headers, "Could Towns get a good shot after doing that?", rev
        )
    assert "Towns can slip" in answer and "pass" in answer and "Brunson" not in answer


async def test_switch_advice_is_not_a_glossary_entry(runtime):
    switch = text_call(action("defend", "switch", defender="Brunson", helper="Towns"))
    await plan(runtime, [switch, switch])
    async with connect(runtime) as client:
        headers = token()
        meaning, rev = await exchange(client, headers, "What does switching on defense mean?", 0)
        advice, _ = await exchange(client, headers, "Should we switch that screen every time?", rev)
    assert "trade who" in meaning
    assert "Switching means" not in advice and "mismatch" in advice
    assert "if" in advice.lower()


@pytest.mark.parametrize(("coverage", "opening"), [("drop", "pull-up"), ("blitz", "short roll")])
async def test_actual_on_ball_coverages_keep_their_distinct_counters(runtime, coverage, opening):
    await plan(runtime, [text_call(action("roll", coverage, handler="Brunson", screener="Towns"))])
    async with connect(runtime) as client:
        answer, _ = await exchange(
            client, token(), f"They {coverage} the Brunson and Towns ball screen. What opens?", 0
        )
    assert opening in answer and "Brunson" in answer and "Towns" in answer
    assert "backdoor" not in answer
