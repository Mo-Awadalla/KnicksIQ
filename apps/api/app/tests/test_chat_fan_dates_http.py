"""A reply may repeat the end date the fan set, but no number around it."""

import httpx
import pytest
from app.tests.support.chat_client import plan, runtime, text_call, token
from app.tests.test_chat_fan_journeys import exchange

__all__ = ["runtime"]

REPLACEMENT = "I cannot verify that claim."


async def ask(runtime, question, draft):
    await plan(runtime, [text_call(draft), text_call(REPLACEMENT)])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        answer, _ = await exchange(client, token(), question, 0)
    return answer


@pytest.mark.parametrize(
    "draft",
    [
        "I can't confirm that split through December 12.",
        "I can't confirm a through-Dec-12 split, so I won't guess.",
        "That covers the regular season thru dec 12th.",
    ],
)
async def test_the_fans_end_date_is_not_an_unchecked_number(runtime, draft):
    assert await ask(runtime, "Give me your Knicks take, just thru dec 12.", draft) == draft


@pytest.mark.parametrize(
    "draft",
    [
        "I can't confirm that split through December 14.",
        "Brunson scored 12 through December 12.",
        "The Knicks are 13-12 through December 12.",
        "Brunson scored through 12 defenders.",
        "They shoot well through December 12.5 of the time.",
    ],
)
async def test_other_dates_and_numbers_stay_withheld(runtime, draft):
    question = "Give me your Knicks take, just thru dec 12."
    assert await ask(runtime, question, draft) == REPLACEMENT


async def test_a_date_the_fan_never_gave_stays_withheld(runtime):
    draft = "I can't confirm that split through December 12."
    assert await ask(runtime, "What exactly is a fast break?", draft) == REPLACEMENT
