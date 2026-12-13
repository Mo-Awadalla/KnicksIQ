import httpx
import pytest
from app.tests.support.chat_client import (
    message,
    plan,
    runtime,
    settled,
    state,
    text_call,
    token,
    turn,
)
from app.tests.test_chat_fan_journeys import exchange

__all__ = ["runtime"]


def connect(runtime):
    return httpx.AsyncClient(base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"})


async def test_tracking_refusal_keeps_only_the_named_subject(runtime):
    await plan(runtime, [])
    async with connect(runtime) as client:
        headers = token()
        prior, rev = await exchange(client, headers, "How many points did Towns score in wins?", 0)
        assert "Towns" in prior
        refusal, rev = await exchange(
            client, headers, "What was Brunson's average defender distance in losses?", rev
        )
        assert "tracking" in refusal and not any(c.isdigit() for c in refusal)
        answer, _ = await exchange(
            client, headers, "How many total minutes did he play in the regular season?", rev
        )
        assert "Brunson" in answer and "70" in answer and "Towns" not in answer
        assert "in losses" not in answer
    assert not (await state(runtime))["requests"]


@pytest.mark.parametrize(
    "question",
    [
        "How did Brunson and Towns shoot from three in the regular season?",
        "Who was our points-per-game leader? Show games played if they differ.",
        "Was the team better from the line at home or on the road?",
    ],
)
async def test_direct_measures_check_the_archive_before_model_prose(runtime, question):
    await plan(runtime, [text_call("My guess is the guards were better.")])
    async with connect(runtime) as client:
        events = await turn(client, token(), message(question))
        assert any(k == "checking" for k, _ in events), question
        assert "My guess" not in settled(events)["exchanges"][0]["reply"]["text"]


async def test_nonstatistical_shooting_question_still_gets_an_opinion(runtime):
    take = "I'd give him the green light when his feet are set."
    await plan(runtime, [text_call(take)])
    async with connect(runtime) as client:
        events = await turn(client, token(), message("Should Brunson shoot from three more often?"))
        assert not any(k == "checking" for k, _ in events)
        assert settled(events)["exchanges"][0]["reply"]["text"] == take
