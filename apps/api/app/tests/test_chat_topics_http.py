"""The chat follows what the fan is talking about, from one message to the next."""

import httpx
import pytest
from app.tests.support.chat_client import (
    current,
    message,
    plan,
    runtime,
    settled,
    state,
    text_call,
    token,
    turn,
)
from app.tests.support.clutch_plays import clutch_plays
from app.tests.support.play_calls import action
from app.tests.support.two_seasons import two_seasons
from app.tests.test_chat_fan_journeys import exchange

__all__ = ["runtime"]

TAKE = "I'd still ride with this group."
SEASON = "the Knicks are 9-11"
CLUTCH = "the Knicks are 1-7"
STAT = "How many points per game does Jalen Brunson average this season?"


async def talk(runtime, *messages):
    """What the model was told for the last message. "~" cuts off the reply to that message."""
    await two_seasons(runtime.url)
    await clutch_plays(runtime.url)
    revision, reply = 0, {}
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=20
    ) as client:
        headers = token()
        for text in messages:
            await plan(runtime, [] if text.startswith("~") else [text_call(TAKE)])
            settled(await turn(client, headers, message(text.lstrip("~"), revision)))
            saved = await current(client, headers)
            revision, reply = saved["revision"], saved["exchanges"][-1]["reply"]
            assert reply["status"] == ("interrupted" if text.startswith("~") else "complete")
    requests = (await state(runtime))["requests"]
    return requests[-1]["messages"][0]["content"] if requests else "", reply["text"]


@pytest.mark.parametrize(
    "messages",
    [
        ("~draw up a play for towns", "are we contenders"),
        ("~how do we guard the pick and roll", "is hart washed"),
        (STAT, "is he overrated"),
        (STAT, "so he fell off"),
        ("why do we keep losing close games", "who would you trade", "why him"),
    ],
)
async def test_a_new_opinion_gets_this_teams_numbers(runtime, messages):
    told, reply = await talk(runtime, *messages)
    assert SEASON in told
    assert reply == TAKE


@pytest.mark.parametrize(
    "messages",
    [
        ("why do we keep losing close games", "why", "you sure", "really", "come on", "and hart?"),
        ("~why do we keep losing close games", "what about shamet"),
        ("who would you trade", "why do we blow leads", "is it brunson"),
    ],
)
async def test_close_games_stay_the_topic(runtime, messages):
    told, _ = await talk(runtime, *messages)
    assert CLUTCH in told


@pytest.mark.parametrize("follow_up", ["what about josh hart", "what about last season"])
async def test_a_stat_follow_up_is_still_a_stat(runtime, follow_up):
    told, reply = await talk(runtime, STAT, follow_up)
    assert SEASON not in told and CLUTCH not in told
    assert reply != TAKE


@pytest.mark.parametrize(
    "change",
    ["What does traveling mean?", "Does the shot clock reset after an offensive rebound?"],
)
async def test_lesson_and_rule_followups_leave_close_games_behind(runtime, change):
    told, reply = await talk(
        runtime, "~why are we losing close games", change, "Say that in plain English"
    )
    assert CLUTCH not in told and SEASON not in told
    assert reply == TAKE


async def test_a_new_definition_does_not_reuse_a_completed_play(runtime):
    play = action("pop", "attach", handler="Brunson", screener="Towns")
    explanation = "Traveling means taking extra steps without a legal dribble."
    await plan(runtime, [text_call(play), text_call(explanation)])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        headers = token()
        answer, revision = await exchange(
            client, headers, "Explain a Brunson and Towns pick and pop.", 0
        )
        assert "Brunson" in answer and "Towns" in answer
        reply, _ = await exchange(client, headers, "What does traveling mean?", revision)
        assert reply == explanation


async def test_a_rule_follow_up_survives_a_reply_that_was_cut_off(runtime):
    _, reply = await talk(
        runtime,
        "Does the shot clock reset after an offensive rebound?",
        "~what does that do to our offense",
        "what if it misses the rim",
    )
    assert "No reset" in reply
