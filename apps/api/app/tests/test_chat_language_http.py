"""Language-boundary regressions through streaming HTTP and persisted replies."""

from __future__ import annotations

import httpx
import pytest
from app.tests.support.chat_client import (
    current,
    message,
    packet,
    plan,
    public_only,
    runtime,
    settled,
    state,
    text_call,
    token,
    turn,
)

__all__ = ["runtime"]

REPLACEMENT = "I cannot verify that claim."


@pytest.mark.parametrize(
    "prose",
    [
        "Let 'em cook. The bench is fun. Hart is a menace.",
        "‘Melo was a bucket.",
        "'Melo was a bucket.",
        "I love this team 'cause they defend.",
        "Let ’em cook ’til the crowd gets loud.",
        "Those '90s Knicks were nasty.",
        "Those 1990s Knicks were nasty.",
        "The 2025-2026 Knicks were fun.",
        "For 2025/26, I like the Knicks' chances.",
        "What if Brunson scored fifty?",
        "What happens if Brunson scores fifty?",
        "If Brunson scored forty, I'd love our chances.",
        "I'd take two wings over one center for this hypothetical roster.",
        "I'd take the three, especially if Hart is wide open.",
        "He's a top-five point guard, easy.",
        "It leaves the weak side open for Anunoby to drive or hit a three.",
        "That creates space for Hart or Shamet to hit a three, or for Towns to roll.",
        "If the big drops, Brunson could pull up and shoot a three.",
        "If OG leaves the corner to roam, the Knicks give up the catch-and-shoot three "
        "from that spot.",
        "Towns can step out and shoot the three.",
        "His ability to shoot the three creates room.",
        "They leave the catch and shoot three open.",
        "Run a two-for-one at the end of the quarter.",
        "I would show a 2-3 zone.",
        "Switch to a 1-3-1 zone for a different look.",
        "A three-two zone could take away the wings.",
        "Compare points allowed per 100 possessions.",
        "That's a fifty-fifty call.",
        "I have twenty concerns about this roster.",
        "A thousand thoughts, but defense comes first.",
        'So I\'m the wrong guy for a "what went down tonight" update.',
        'I cannot answer a "who won tonight" question without live news.',
        'Your "what changed" request needs current reporting.',
    ],
)
async def test_language_prose_streams_unchanged(runtime, prose):
    await plan(runtime, [text_call(prose)])
    headers = token()
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=20
    ) as client:
        updates = await turn(client, headers, message("What exactly is a fast break?"))
        persisted = await current(client, headers)
    public_only(updates)
    assert "".join(data["text"] for kind, data in updates if kind == "delta") == prose
    assert settled(updates) == persisted
    assert persisted["exchanges"][0]["reply"]["text"] == prose
    assert persisted["exchanges"][0]["reply"]["status"] == "complete"
    assert len((await state(runtime))["requests"]) == 1


@pytest.mark.parametrize(
    "unsupported",
    [
        "Brunson went for forty on Boston.",
        "Brunson had forty against Boston.",
        "Brunson had forty last night.",
        "The Knicks beat Boston by twelve.",
        "He was putting up thirty a night.",
        "Brunson was averaging thirty a game.",
        "Brunson hung forty on Boston.",
        "Brunson torched Boston for forty.",
        "Brunson drops forty on Boston.",
        "They went fifty and thirty.",
        "Ewing made eleven All-Star teams.",
        "Brunson hit seven triples.",
        "Shamet hit a three.",
        "Shamet hit a catch-and-shoot three.",
        "Brunson hit the three last night.",
        "I'd take the three assists he had last night.",
        "I'd take the three, but Hart hit five threes last night.",
        "He can shoot three shots.",
        "They left the catch-and-shoot three open, and Hart made five threes.",
        "Hart was able to hit a three against Boston.",
        "He created space for Anunoby to hit a three last night.",
        "That creates space for Hart to hit three shots.",
        "He can shoot a three, and Brunson hit four triples.",
        "Unless I'm misremembering Brunson scored forty on Boston.",
        "If you recall Brunson scored forty on Boston that night.",
        "If he's healthy — and Brunson scored forty last time — we win.",
        "If he's healthy (Brunson scored forty last time) we win.",
        "I'd take Brunson's forty against Boston over anything.",
        "Imagine forgetting Brunson's forty-point night against Boston.",
        "He shot a hundred percent from the line.",
        "He scored fifty-fifty points.",
        "He scored two-for-one points.",
        "The Knicks lost 2-3.",
        "They played a 2-3 zone and gave up 108 points.",
        "They allowed 103 points per 100 possessions.",
        "That game had 100 possessions.",
        "Hart had seven rebounds per 100 possessions.",
        "The Knicks scored 90 in the '90s.",
        "The 2025-2026 Knicks scored forty.",
        "Brunson scored forty in 2026.",
        "Brunson said 'em cook.'",
        "Brunson said 'no.'",
        "Brunson said ‘Melo was a bucket.’",
        "Brunson said 'trade me",
        'Brunson said "what went down tonight".',
        '"what went down tonight".',
        'Brunson said the "what went down tonight" update was accurate.',
        'Your "Brunson scored forty" update is accurate.',
        'The "2026 championship" update is accurate.',
    ],
)
async def test_asserted_stats_years_and_quotes_stay_withheld(runtime, unsupported):
    await plan(runtime, [text_call(unsupported), text_call(REPLACEMENT)])
    headers = token()
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=20
    ) as client:
        updates = await turn(client, headers, message("What exactly is a fast break?"))
        persisted = await current(client, headers)
    public_only(updates)
    assert "".join(data["text"] for kind, data in updates if kind == "delta") == REPLACEMENT
    assert settled(updates) == persisted
    assert persisted["exchanges"][0]["reply"]["text"] == REPLACEMENT
    assert persisted["exchanges"][0]["reply"]["status"] == "complete"
    assert len((await state(runtime))["requests"]) == 2


async def test_fragmented_elisions_release_individual_sentences(runtime):
    prose = "Let 'em cook. The bench is fun. Hart is a menace."
    await plan(
        runtime,
        [
            {
                "steps": [
                    *({"data": packet(char)} for char in prose),
                    {"data": packet(finish="stop")},
                    {"data": "[DONE]"},
                ]
            }
        ],
    )
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=20
    ) as client:
        updates = await turn(client, token(), message("What exactly is a fast break?"))
    deltas = [data["text"] for kind, data in updates if kind == "delta"]
    assert deltas == ["Let 'em cook.", " The bench is fun.", " Hart is a menace."]
    assert settled(updates)["exchanges"][0]["reply"]["status"] == "complete"
    assert len((await state(runtime))["requests"]) == 1
