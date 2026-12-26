"""A ready answer, a clarification and a generated opinion have different failure modes."""

import asyncio
import copy
from types import SimpleNamespace

import httpx
import pytest
from app.evaluation.collection_transport import collect_case
from app.evaluation.labels import ExpectationCase
from app.evaluation.observations import canonical_digest, parse_record
from app.evaluation.scoring_chat import score_chat_case
from app.tests.support.chat_client import (
    current,
    message,
    packet,
    plan,
    runtime,
    settled,
    state,
    text_call,
    token,
    turn,
)
from app.tests.support.conversation_runtime import ConversationRuntime
from app.tests.test_chat_fan_journeys import exchange

__all__ = ["runtime"]


def exhausted():
    return {"steps": [{"data": packet(finish="length")}, {"data": "[DONE]"}]}


async def test_checked_results_do_not_wait_for_a_formatter(runtime):
    await plan(runtime, [exhausted()] * 3)
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        headers = token()
        answer, rev = await exchange(
            client, headers, "What was the Knicks highest-scoring game?", 0
        )
        assert "113" in answer and "BOS" in answer and "2026-01-03" in answer, answer
        follow, rev = await exchange(client, headers, "What was the final score of that game?", rev)
        assert "113" in follow and "100" in follow and "2026-01-03" in follow
        assert not (await state(runtime))["requests"]
        events = await turn(client, headers, message("What's your take on our bench?", rev))
        saved = await current(client, headers)
        assert settled(events) == saved
        reply = saved["exchanges"][-1]["reply"]
        assert reply["status"] == "interrupted" and reply["reason"] == "incomplete"
        assert reply["text"] == ""
    assert len((await state(runtime))["requests"]) <= 2


@pytest.mark.parametrize("event", ["collapse", "collpase", "scoring run"])
async def test_undefined_run_asks_for_a_measure_without_inventing_a_game(runtime, event):
    await plan(runtime, [text_call("<｜DSML｜ calls>\n"), text_call("They scored 999 points.")])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        answer, _ = await exchange(client, token(), f"What was NY's worst {event}?", 0)
    assert "?" in answer and "unanswered" in answer.lower() and "lead" in answer.lower()
    assert "999" not in answer and "DSML" not in answer
    assert not (await state(runtime))["requests"]


async def test_unspecified_sequence_asks_for_the_game_not_an_invented_quote(runtime):
    await plan(
        runtime, [text_call("Which Boston game?"), text_call('He said "game over".'), exhausted()]
    )
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        headers = token()
        _, rev = await exchange(
            client, headers, "How did the Knicks lose the lead against Boston?", 0
        )
        answer, _ = await exchange(client, headers, "What happened next?", rev)
    assert "game" in answer.lower() and "?" in answer and "game over" not in answer
    assert not (await state(runtime))["requests"]


async def test_parallel_chat_runtimes_do_not_share_a_provider_or_conversation(tmp_path):
    headers = token()

    async def run(name, response):
        directory = tmp_path / name
        directory.mkdir()
        service = ConversationRuntime(directory)
        try:
            await service.start()
            await plan(service, [text_call(response)])
            async with httpx.AsyncClient(
                base_url=service.base_url, headers={"X-Forwarded-Proto": "https"}
            ) as client:
                answer, _ = await exchange(client, headers, "What exactly is a fast break?", 0)
                return answer
        finally:
            await service.stop()

    async with asyncio.TaskGroup() as group:
        first = group.create_task(run("first", "I'd start Hart."))
        second = group.create_task(run("second", "I'd bring Hart off the bench."))
    assert first.result() == "I'd start Hart."
    assert second.result() == "I'd bring Hart off the bench."


async def test_scoring_binds_each_live_reply_to_its_own_command_and_snapshot(tmp_path):
    runtime = ConversationRuntime(tmp_path, overrides={"ENVIRONMENT": "development"})
    prior = "What's your take on Hart?"
    second = "What about his passing?"
    case = ExpectationCase.from_dict(
        {
            "id": "context-case",
            "category": "follow_ups",
            "question": "What makes that useful?",
            "context": [
                {"role": "user", "content": prior},
                {"role": "assistant", "content": "He cuts well."},
                {"role": "user", "content": second},
                {"role": "assistant", "content": "He finds cutters."},
            ],
            "proposed_expectation": {"disposition": "clarify"},
        }
    )
    await runtime.start()
    try:
        await plan(
            runtime,
            [
                text_call("I love his rebounding."),
                text_call("He looks up the floor early."),
                text_call("It starts the break."),
            ],
        )
        record = await asyncio.to_thread(
            collect_case, runtime.base_url, case, season="2025-26", timeout=10
        )
    finally:
        await runtime.stop()
    assert record["response"]["text"] == "It starts the break.", record["response"].get("error")

    def score(row):
        row["response_sha256"] = canonical_digest(row["response"])
        return score_chat_case(case, parse_record(row), SimpleNamespace(version="fixture"), None)

    valid = score(record)
    assert valid.integrity and not valid.reviewed, valid.codes
    for path, value in [
        (("declared_context", 1, "content"), "A different fixture."),
        (("declared_context", 0, "role"), "assistant"),
        (("context_turns",), []),
        (("context_turns", 0, "request", "message"), "A different question."),
        (("context_turns", 0, "request", "expected_revision"), False),
        (("context_turns", 0, "response", "status"), "interrupted"),
        (("context_turns", 1, "request", "request_id"), record["request_id"]),
        (("context_turns", 1, "response", "revision"), 2),
        (("context_turns", 1, "response", "text"), "A different reply."),
        (("context_turns", 1, "response", "snapshot", "exchanges", 0, "reply", "text"), "Edited."),
        (("response", "snapshot", "exchanges", 1, "reply", "text"), "He finds cutters."),
        (("response", "snapshot", "exchanges", 0, "message"), "A different question."),
    ]:
        altered = copy.deepcopy(record)
        node = altered
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value
        result = score(altered)
        assert not result.integrity and "request_context_mismatch" in result.codes, path
