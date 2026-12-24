"""No reply may contain an em dash, as it streams or after a reload."""

import httpx
import pytest
from app.tests.support.chat_client import packet, plan, runtime, text_call, token
from app.tests.test_chat_fan_journeys import exchange, seed

__all__ = ["runtime"]


async def reply_to(runtime, *pieces):
    """The model streams these pieces. `exchange` checks the stream, the save and a replay."""
    steps = [{"data": packet(piece)} for piece in pieces]
    await plan(runtime, [{"steps": [*steps, {"data": packet(finish="stop")}, {"data": "[DONE]"}]}])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=20
    ) as client:
        reply, _ = await exchange(client, token(), "Give me your take", 0)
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
        (["Trust the group \u2014\n", "Give it time."], "Trust the group,\nGive it time."),
    ],
)
async def test_a_dash_becomes_plain_punctuation(runtime, pieces, expected):
    assert await reply_to(runtime, *pieces) == expected


async def test_ranges_hyphens_and_paragraphs_survive(runtime):
    text = "Compare 2026\u201327 with 2025-26.\n\nWatch the catch-and-shoot looks."
    assert await reply_to(runtime, text) == text


async def test_an_answer_the_model_did_not_write_has_no_dash(runtime):
    await seed(runtime)
    await plan(runtime, [])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=20
    ) as client:
        reply, _ = await exchange(
            client,
            token(),
            "How many points per game does Jalen Brunson average in the regular season?",
            0,
        )
    assert "points per game" in reply
    assert "\u2014" not in reply


async def test_a_repaired_reply_does_not_repeat_a_sentence_that_had_a_dash(runtime):
    opening = "Trust the group \u2014 give it time."
    await plan(
        runtime,
        [
            text_call(f"{opening} The final score was 112-98."),
            text_call(f"{opening} Watch the corners."),
        ],
    )
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=20
    ) as client:
        reply, _ = await exchange(client, token(), "Give me your take", 0)
    assert reply == "Trust the group, give it time. Watch the corners."
