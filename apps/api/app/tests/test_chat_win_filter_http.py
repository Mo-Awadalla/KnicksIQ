"""Asking whether the Knicks can win is not asking about the games they won."""

import httpx
import pytest
from app.tests.support.chat_client import plan, runtime, state, text_call, token
from app.tests.test_chat_fan_journeys import exchange, seed

__all__ = ["runtime"]


def connect(runtime):
    return httpx.AsyncClient(base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"})


@pytest.mark.parametrize(
    "followup",
    [
        "good enough to win it all?",
        "can we win the title",
        "what does it take to win",
        "Is our offense or our defense the real reason we win?",
    ],
)
async def test_asking_about_winning_gets_an_opinion_not_a_wins_only_record(runtime, followup):
    await seed(runtime)
    take = "They need more stops."
    await plan(runtime, [text_call(take), text_call(take)])
    async with connect(runtime) as client:
        headers = token()
        _, rev = await exchange(client, headers, "How good are the Knicks this season?", 0)
        answer, _ = await exchange(client, headers, followup, rev)
    request = (await state(runtime))["requests"][-1]
    assert answer == take
    assert "over 8 archived games" not in str(request["messages"])
    assert "clear up what they mean" not in str(request["messages"])


async def test_a_forecast_for_a_game_is_still_declined(runtime):
    await seed(runtime)
    await plan(runtime, [])
    async with connect(runtime) as client:
        answer, _ = await exchange(client, token(), "Will the Knicks win tomorrow?", 0)
    assert "can't verify live updates" in answer


@pytest.mark.parametrize(
    "population",
    [
        "in wins",
        "when we win",
        "when they win",
        "when we manage to win",
        "when the Knicks go on to win",
        "in games we find a way to win",
        "if we manage to win",
        "every time we manage to win",
        "when our team manages to win",
        "when he helps us to win",
    ],
)
async def test_naming_the_games_they_won_still_filters_to_wins(runtime, population):
    await seed(runtime)
    await plan(runtime, [])
    async with connect(runtime) as client:
        answer, _ = await exchange(
            client,
            token(),
            f"What were Brunson's points per game {population} in the regular season?",
            0,
        )
    assert "25.0 points per game" in answer and "7 appearances" in answer, answer
    assert "in wins" in answer, answer


@pytest.mark.parametrize("condition", ["when", "if"])
async def test_a_forecast_word_does_not_hide_the_games_they_won(runtime, condition):
    await seed(runtime)
    await plan(runtime, [])
    async with connect(runtime) as client:
        answer, _ = await exchange(
            client, token(), f"How many points will Brunson score {condition} we win?", 0
        )
    assert "175" in answer and "in wins" in answer, answer
