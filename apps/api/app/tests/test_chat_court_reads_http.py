"""Real chat must turn a legal play into a checked read without asking another model."""

import httpx
import pytest
from app.tests.support.chat_client import (
    message,
    plan,
    runtime,
    settled,
    state,
    text_call,
    token,
    turn,
)
from app.tests.support.play_calls import action
from app.tests.test_chat_fan_journeys import exchange

__all__ = ["runtime"]


def connect(runtime):
    return httpx.AsyncClient(base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"})


@pytest.mark.parametrize("inside_first", [False, True])
async def test_reverse_the_coverage_not_the_matchup(runtime, inside_first):
    inside = ("Their center drops to protect the rim. Who gets the shot?", "drop")
    outside = ("Their center stays attached to the shooter. Who benefits?", "attach")
    branches = (inside, outside) if inside_first else (outside, inside)
    await plan(
        runtime,
        [
            text_call(action("pop", coverage, handler="Towns", screener="Brunson"))
            for _, coverage in branches
        ],
    )
    async with connect(runtime) as client:
        headers, rev = token(), 0
        for question, coverage in branches:
            if not rev:
                question = (
                    "Towns handles the ball and Brunson sets the screen for a pick and pop. "
                    + question
                )
            answer, rev = await exchange(client, headers, question, rev)
            assert "Brunson" in answer and "Towns" in answer
            if coverage == "drop":
                assert (
                    "outside" in answer and "shot" in answer and "Brunson" in answer.split(".")[0]
                )
            else:
                assert "drive" in answer and "Towns" in answer.split(".")[0]
                assert "Brunson is open" not in answer
    assert len((await state(runtime))["requests"]) <= 2


async def test_missing_actor_in_free_prose_cannot_silence_a_verified_kickout(runtime):
    await plan(
        runtime,
        [
            text_call(action("offball", "stay", wing="Brunson")),
            text_call(action("drive", "help", handler="Towns", wing="Brunson")),
        ],
    )
    async with connect(runtime) as client:
        headers = token()
        first, rev = await exchange(client, headers, "Why put Brunson in the corner?", 0)
        assert "Brunson" in first and "corner" in first and "drive" in first
        second, _ = await exchange(client, headers, "What if his defender helps on Towns?", rev)
        assert "Brunson" in second and "Towns" in second and "pass" in second
        assert "open" in second and "defender is open" not in second


async def test_switching_lesson_keeps_the_two_sides_separate(runtime):
    defense = action("defend", "switch", defender="Brunson", helper="Towns")
    await plan(runtime, [text_call(defense), text_call(defense)])
    async with connect(runtime) as client:
        headers = token()
        meaning, rev = await exchange(client, headers, "What does switching on defense mean?", 0)
        assert "Brunson" in meaning and "Towns" in meaning and "guard" in meaning
        risk, _ = await exchange(client, headers, "Why could that be bad?", rev)
        assert risk != meaning and "Brunson" in risk and "Towns" in risk
        assert any(w in risk.lower() for w in ("smaller", "bigger", "quicker", "mismatch"))


async def test_rebound_tradeoff_changes_possession_only_after_a_miss(runtime):
    await plan(
        runtime,
        [
            text_call(action("rebound", "both")),
            text_call(action("balance", "retreat")),
        ],
    )
    async with connect(runtime) as client:
        headers = token()
        rules, rev = await exchange(
            client, headers, "Explain offensive rebounds vs defensive rebounds.", 0
        )
        assert all(word in rules.lower() for word in ["team", "offensive", "defensive", "miss"])
        trade, _ = await exchange(client, headers, "Why not chase every miss?", rev)
        assert "back" in trade and "break" in trade and "miss" in trade
        assert "putback" not in trade and "retreat coverage" not in trade


@pytest.mark.parametrize("coverage", ["switch", "drop", "blitz"])
async def test_screen_read_is_not_a_free_form_assignment(runtime, coverage):
    await plan(runtime, [text_call(action("roll", coverage, handler="Towns", screener="Brunson"))])
    async with connect(runtime) as client:
        result, _ = await exchange(
            client,
            token(),
            "Brunson sets the screen for Towns. How do we attack their " + coverage + "?",
            0,
        )
        assert "Brunson" in result and "Towns" in result
        assert "Towns rolls" not in result and "Brunson" in result.split(".")[0]
        assert "roll" in result.lower() or "screen" in result.lower()


async def test_out_of_roster_roles_are_rejected_before_any_delta(runtime):
    bad = action("roll", "switch", handler="Brunson", screener="Guy Who Never Played")
    await plan(runtime, [text_call(bad), text_call(bad)])
    async with connect(runtime) as client:
        got = await turn(
            client, token(), message("How would you beat the switch with a ball screen?")
        )
        assert not any(kind == "delta" for kind, _ in got)
        assert settled(got)["exchanges"][0]["reply"]["status"] == "interrupted"


async def test_defensive_help_followup_cannot_silently_switch_teams(runtime):
    await plan(
        runtime,
        [
            text_call(action("defend", "man", defender="Brunson")),
            text_call(action("offball", "stay", wing="Towns")),
            text_call(action("defend", "help", defender="Brunson")),
        ],
    )
    async with connect(runtime) as client:
        headers = token()
        _, rev = await exchange(client, headers, "Should Brunson guard their wing?", 0)
        result, _ = await exchange(
            client, headers, "What do we give up if he leaves the corner?", rev
        )
        assert "Brunson" in result and "opponent" in result and "corner" in result
        assert "Towns" not in result


async def test_same_big_staying_outside_answers_who_without_repeating_the_opener(runtime):
    play = action("pop", "attach", handler="Brunson", screener="Towns")
    await plan(runtime, [text_call(play), text_call(play)])
    async with connect(runtime) as client:
        headers = token()
        start, rev = await exchange(client, headers, "Explain a Brunson and Towns pick and pop.", 0)
        result, _ = await exchange(
            client, headers, "Who benefits if their big stays attached?", rev
        )
        assert result != start
        assert result.startswith("Brunson") and "Towns" in result and "drive" in result
