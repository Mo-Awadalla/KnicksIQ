"""A short date must select the same games as the same date written in full."""

import httpx
import pytest
from app.tests.support.chat_client import plan, runtime, token
from app.tests.test_chat_fan_journeys import exchange, seed

__all__ = ["runtime"]

SEASON = "How many points per game does Jalen Brunson average in the regular season?"


async def answers(runtime, *questions):
    await seed(runtime)
    await plan(runtime, [])
    replies = []
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=20
    ) as client:
        for question in questions:
            reply, _ = await exchange(client, token(), question, 0)
            replies.append(reply)
    return replies


@pytest.mark.parametrize(
    ("short", "full"),
    [
        ("through Feb 10", "through February 10"),
        ("thru feb 10", "through February 10"),
        ("through Feb. 10th", "through February 10"),
        ("thru february 10th", "through February 10"),
        ("up to Feb 10", "through February 10"),
        ("as of Feb 10", "through February 10"),
        ("until Feb 10, 2026", "through February 10, 2026"),
        ("through 2/10", "through February 10"),
        ("before Feb 10", "before February 10"),
        ("since Feb 10", "since February 10"),
        ("from feb 1 to feb 10", "from February 1 to February 10"),
        ("in Feb", "in February"),
    ],
)
async def test_a_short_date_selects_the_same_games(runtime, short, full):
    stem = "How many points per game did Jalen Brunson average in the regular season"
    season, expected, answer = await answers(runtime, SEASON, f"{stem} {full}?", f"{stem} {short}?")
    assert "points per game" in expected
    assert expected != season
    assert answer == expected


@pytest.mark.parametrize(
    "question",
    [
        "How many points per game does Jalen Brunson average in the regular season as of now?",
        "Up to this point, how many points per game does Jalen Brunson average "
        "in the regular season?",
    ],
)
async def test_wording_without_a_date_keeps_the_whole_season(runtime, question):
    season, answer = await answers(runtime, SEASON, question)
    assert answer == season
