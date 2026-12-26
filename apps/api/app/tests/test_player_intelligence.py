"""Player windows through the public chat route and saved conversation."""

import httpx
from app.tests.support.chat_client import plan, runtime, text_call, token
from app.tests.test_chat_fan_journeys import exchange

__all__ = ["runtime"]


async def test_comparison_uses_each_players_last_two_appearances(runtime):
    # Brunson missed the middle game; Towns played all three.
    await plan(runtime, [text_call("[[f1]] [[f2]]")])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        answer, _ = await exchange(
            client, token(), "Compare JB and KAT scoring over their last two appearances.", 0
        )
    assert "Brunson" in answer and "25.0" in answer, answer
    assert "Towns" in answer and "17.5" in answer, answer
