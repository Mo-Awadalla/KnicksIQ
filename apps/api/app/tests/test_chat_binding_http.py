"""Every reply belongs to its own conversation, runtime and command."""

import asyncio
import copy
from types import SimpleNamespace

from app.evaluation.collection_transport import collect_case
from app.evaluation.labels import ExpectationCase
from app.evaluation.observations import canonical_digest, parse_record
from app.evaluation.scoring_chat import score_chat_case
from app.tests.support.chat_client import client_for, exchange, plan, text_call, token
from app.tests.support.conversation_runtime import ConversationRuntime


async def test_parallel_chat_runtimes_do_not_share_a_provider_or_conversation(tmp_path):
    headers = token()

    async def run(name, response):
        directory = tmp_path / name
        directory.mkdir()
        service = ConversationRuntime(directory)
        try:
            await service.start()
            await plan(service, [text_call(response)])
            async with client_for(service) as client:
                answer, _ = await exchange(client, headers, "What exactly is a fast break?")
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
