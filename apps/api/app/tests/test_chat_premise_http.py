from __future__ import annotations

import httpx
from app.tests.support.chat_client import (
    current,
    message,
    plan,
    runtime,
    settled,
    text_call,
    token,
    turn,
)

__all__ = ["runtime"]


async def test_prior_stat_is_not_the_fans_request(runtime):
    prompts = [
        (
            "Brunson had 30 points against Boston. Should we keep running everything through him?",
            "I'd still use him as a decoy if the defense loads up early.",
        ),
        (
            "Towns hit half his shots against Boston. Was keeping him on the bench late "
            "a good call or a mistake?",
            "I'd want his spacing unless they keep attacking him on defense.",
        ),
        (
            "Hart shot 25.5% from deep. Does that make him a bad fit next to another non-shooter?",
            "It makes the spacing harder unless he screens or cuts when his defender helps.",
        ),
        (
            "He scored a lot against Boston, but should we actually play faster?",
            "I'd push after a stop while the defense is scattered.",
        ),
    ]
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        failures = []
        for question, reply in prompts:
            headers = token()
            await plan(runtime, [text_call(reply)])
            events = await turn(client, headers, message(question))
            saved = settled(events)
            assert saved == await current(client, headers)
            if (
                any(kind == "checking" for kind, _ in events)
                or saved["exchanges"][-1]["reply"]["text"] != reply
            ):
                failures.append((question, saved["exchanges"][-1]["reply"]["text"]))
        assert not failures, failures


async def test_request_for_evidence_after_fan_opinion_keeps_both_players(runtime):
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        events = await turn(
            client,
            token(),
            message(
                "I think Towns drives the offense. "
                "Who scored more total points in the regular season, Towns or Brunson?"
            ),
        )
        reply = settled(events)["exchanges"][-1]["reply"]["text"]
        assert "Towns" in reply and "Brunson" in reply and "50" in reply and "51" in reply, reply
