"""A rambling provider cannot stall the app or fill the chat."""

import pytest
from app.tests.support.chat_client import (
    client_for,
    exchange,
    plan,
    runtime,
    state,
    text_call,
    token,
)

__all__ = ["runtime"]


@pytest.mark.parametrize("ramble", ["Keep the ball moving. " * 2_000, "so " * 12_000, "x" * 40_000])
async def test_a_long_reply_is_cut_to_the_limit_and_the_app_stays_responsive(runtime, ramble):
    await plan(runtime, [text_call(ramble)])
    async with client_for(runtime, 10) as client:
        reply, _ = await exchange(client, token(), "What exactly is a fast break?")
        assert (await client.get("/health/live")).status_code == 200
    assert 3_900 <= len(reply) <= 4_000
    assert ramble.startswith(reply)
    assert len((await state(runtime))["requests"]) == 1


async def test_an_unchecked_figure_inside_a_long_reply_is_still_found(runtime):
    draft = "Brunson was " + "so " * 200 + "good for 23.5 points. That was wild."
    await plan(runtime, [text_call(draft), text_call("He was cooking.")])
    async with client_for(runtime, 10) as client:
        reply, _ = await exchange(client, token(), "What exactly is a fast break?")
    assert reply == "He was cooking."
    assert len((await state(runtime))["requests"]) == 2
