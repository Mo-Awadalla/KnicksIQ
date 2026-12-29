"""No reply may contain an em dash, when it arrives or after a reload."""

import pytest
from app.conversation.writer import ATTEMPTS
from app.tests.support.chat_client import (
    client_for,
    exchange,
    packet,
    plan,
    plan_call,
    runtime,
    text_call,
    token,
)

__all__ = ["runtime"]


async def reply_to(runtime, *pieces):
    """The model streams these pieces. `exchange` checks the stream, the save and a replay."""
    steps = [{"data": packet(piece)} for piece in pieces]
    await plan(runtime, [{"steps": [*steps, {"data": packet(finish="stop")}, {"data": "[DONE]"}]}])
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), "Give me your take")
    return reply


@pytest.mark.parametrize(
    ("pieces", "expected"),
    [
        (["Trust the group \u2014 give it time."], "Trust the group, give it time."),
        (["Trust the group\u2014give it time."], "Trust the group, give it time."),
        (["The bench \u2014 all of it \u2014 matters."], "The bench, all of it, matters."),
        (["\u2014 Trust the group."], "Trust the group."),
        (["Trust the group, \u2014 really."], "Trust the group, really."),
        (["Trust the group \u2014."], "Trust the group."),
        (["Trust the group -- give it time."], "Trust the group, give it time."),
        (["Trust the group \u2013 give it time."], "Trust the group, give it time."),
        (["Trust the group ", "\u2014", " give it time."], "Trust the group, give it time."),
        (["Trust the group. ", "\u2014 Give it time."], "Trust the group. Give it time."),
        (["Trust the group \u2014\n", "give it time."], "Trust the group,\ngive it time."),
    ],
)
async def test_a_dash_becomes_plain_punctuation(runtime, pieces, expected):
    assert await reply_to(runtime, *pieces) == expected


async def test_seasons_and_hyphens_survive(runtime):
    text = "Compare 2026-27 with 2025-26. Watch the catch-and-shoot looks."
    assert await reply_to(runtime, text) == text


async def test_a_repaired_reply_has_no_dash_either(runtime):
    opening = "Trust the group \u2014 give it time."
    await plan(
        runtime,
        [
            text_call(f"{opening} The final score was 112-98."),
            text_call(f"{opening} Watch the corners."),
        ],
    )
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), "Give me your take")
    assert reply == "Trust the group, give it time. Watch the corners."


@pytest.mark.parametrize("path", ["clarification", "fallback"])
async def test_planner_wording_has_no_dash(runtime, path):
    plan_reply = {"ask": "Which one \u2014 Boston or Miami?"}
    if path == "fallback":
        plan_reply = {
            "queries": [{"id": "a", "rows": "team_games", "select": {"wins": "count(won)"}}],
            "claim": "the Knicks won \u2014 every time",
            "verdict": "a.wins == 3",
        }
    await plan(runtime, [plan_call(plan_reply), *[text_call("")] * ATTEMPTS])
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), "Did we win?")
    assert "\u2014" not in reply
