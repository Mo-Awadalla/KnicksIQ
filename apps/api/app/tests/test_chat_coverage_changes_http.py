"""A counterfactual changes only the assignments the fan specified."""

import httpx
import pytest
from app.tests.support.chat_client import plan, runtime, state, text_call, token
from app.tests.support.play_calls import action
from app.tests.test_chat_fan_journeys import exchange

__all__ = ["runtime"]


def connect(runtime):
    return httpx.AsyncClient(base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"})


@pytest.mark.parametrize(
    ("opener", "condition", "before", "after", "required", "wrong"),
    [
        (
            "Use Towns as the corner shooter on a Brunson drive.",
            "What if his defender doesn't help off him?",
            action("drive", "help", handler="Brunson", wing="Towns"),
            action("drive", "stay", handler="Brunson", wing="Towns"),
            "less help",
            "Towns is open",
        ),
        (
            "Have Brunson handle a pick and pop with Towns.",
            "What if their big doesn't sag?",
            action("pop", "drop", handler="Brunson", screener="Towns"),
            action("pop", "attach", handler="Brunson", screener="Towns"),
            "drive",
            "Towns gets the outside shot",
        ),
        (
            "Should Brunson guard the wing?",
            "What if he never leaves his man?",
            action("defend", "help", defender="Brunson"),
            action("defend", "stay", defender="Brunson"),
            "Brunson",
            "Brunson leaves",
        ),
        (
            "Brunson and Towns high pick and roll?",
            "Now Towns has the ball and Brunson sets the screen.",
            action("roll", "drop", handler="Brunson", screener="Towns"),
            action("roll", "drop", handler="Towns", screener="Brunson"),
            "Brunson screen for Towns",
            "Towns screen for Brunson",
        ),
        (
            "Brunson and Towns high pick and roll?",
            "On that same play, what if Brunson guards the screener?",
            action("roll", "drop", handler="Brunson", screener="Towns"),
            action("defend", "man", defender="Brunson"),
            "Brunson",
            "Towns screen for Brunson",
        ),
    ],
)
async def test_role_and_coverage_changes(
    runtime, opener, condition, before, after, required, wrong
):
    await plan(runtime, [text_call(before), text_call(after)])
    async with connect(runtime) as client:
        headers = token()
        _, rev = await exchange(client, headers, opener, 0)
        result, _ = await exchange(client, headers, condition, rev)
        assert required in result and wrong not in result, result


async def test_guard_chasing_the_ball_is_not_the_drop_big(runtime):
    await plan(runtime, [text_call(action("defend", "drop", defender="Towns", helper="Brunson"))])
    async with connect(runtime) as client:
        answer, _ = await exchange(
            client,
            token(),
            "If Brunson fights over the screen and Towns drops, what's the risk?",
            0,
        )
        assert "Towns stays deep" in answer and "Brunson gets stuck" in answer


async def test_historical_scheme_is_not_a_coaching_opinion_or_box_score(runtime):
    await plan(runtime, [text_call(action("defend", "zone"))])
    async with connect(runtime) as client:
        answer, _ = await exchange(client, token(), "Did the Knicks use zone against Miami?", 0)
        assert "zone" in answer and "can't verify" in answer and "points" not in answer
        assert not (await state(runtime))["requests"]
