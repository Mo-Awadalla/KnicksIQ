from __future__ import annotations

import httpx
from app.tests.support.chat_client import current, message, runtime, settled, token, turn
from app.tests.test_chat_measure_set_http import seed_measure_sets

__all__ = ["runtime"]


async def test_fan_chat_keeps_each_measure_unit_and_its_own_denominator(runtime):
    await seed_measure_sets(runtime.url)
    conversations = {
        "shared average": (
            (
                "How many points and assists did Brunson average in the 2025-26 regular season?",
                ("25.0 points per game", "5.0 assists per game", "2 appearances"),
            ),
        ),
        "mixed units and record as a verb": (
            (
                "How many total points and assists per game did Brunson record "
                "in the regular season?",
                ("50 total points", "5.0 assists per game", "2 appearances"),
            ),
            (
                "And what were his averages for those stats?",
                ("25.0 points per game", "5.0 assists per game", "2 appearances"),
            ),
        ),
        "mixed units in the other order": (
            (
                "What were Brunson's points per game and total assists in the regular season?",
                ("25.0 points per game", "10 total assists", "2 appearances"),
            ),
        ),
        "shooting counts and pooled rate": (
            (
                "How many free throws per game did Towns attempt in the regular season, "
                "and what was his free-throw percentage?",
                ("1.3 attempted free throws per game", "75.0%", "3 of 4", "3 appearances"),
            ),
            (
                "And what were his totals for those stats?",
                ("4 attempted free throws", "75.0%", "3 of 4", "3 appearances"),
            ),
            (
                "How many free throws did he make per appearance in those same games?",
                ("1.0 made free throws per game", "3 appearances"),
            ),
        ),
        "unnamed shooting follow-up": (
            (
                "How many free throws did Towns attempt in the regular season?",
                ("4 attempted free throws", "3 appearances"),
            ),
            (
                "What about per game played, and what percentage did he shoot?",
                ("1.3 attempted free throws per game", "75.0%", "3 of 4", "3 appearances"),
            ),
        ),
        "team result rates use all final games": (
            (
                "What were the Knicks' points per game, win percentage and loss percentage "
                "in the regular season?",
                (
                    "104.3 points per game",
                    "66.7% win percentage",
                    "33.3% loss percentage",
                    "3 games",
                ),
            ),
        ),
    }
    failures = []
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=20
    ) as client:
        for name, steps in conversations.items():
            headers = token()
            revision = 0
            for question, expected in steps:
                snapshot = settled(await turn(client, headers, message(question, revision)))
                revision = snapshot["revision"]
                reply = snapshot["exchanges"][-1]["reply"]["text"].lower()
                if missing := tuple(value for value in expected if value not in reply):
                    failures.append((name, question, missing, reply))
                assert await current(client, headers) == snapshot
    assert not failures, "\n".join(map(str, failures))
