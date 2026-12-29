"""Real HTTP regressions for the season conversation boundary.

The scripted upstream proves protocol behavior, not model voice or factual quality.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from app.tests.support.chat_client import (
    client_for,
    current,
    events,
    exchange,
    generating,
    ledger,
    message,
    packet,
    plan,
    plan_call,
    public_only,
    release,
    retry_of,
    runtime,
    said,
    settled,
    state,
    text_call,
    token,
    turn,
)
from app.tests.support.conversation_runtime import ConversationRuntime

__all__ = ["runtime"]


async def test_unfinished_text_stays_private_and_replay_does_not_generate(runtime):
    await plan(runtime, [text_call("The Knicks were dangerous.", "finish")])
    headers, command = token(), message()
    async with client_for(runtime) as client:
        async with client.stream("POST", "/chat/turns", headers=headers, json=command) as response:
            assert response.status_code == 200
            iterator = events(response)
            async with asyncio.timeout(10):
                items = [await anext(iterator), await anext(iterator)]
            await generating(runtime, writers=1)
            assert [name for name, _ in items] == ["accepted", "checking"]
            writing = (await current(client, headers))["exchanges"][0]["reply"]
            assert (writing["status"], writing["text"]) == ("writing", "")
            await release(runtime, "finish")
            items += [item async for item in iterator]
        public_only(items)
        assert [name for name, _ in items] == ["accepted", "checking", "delta", "settled"]
        assert said(items) == "The Knicks were dangerous."
        canonical = settled(items)
        assert canonical["exchanges"][0]["reply"]["text"] == said(items)
        replay = await turn(client, headers, command)
        assert [name for name, _ in replay] == ["settled"] and settled(replay) == canonical
    seen = await state(runtime)
    assert len(seen["requests"]) == len(seen["plan_requests"]) == 1


async def test_duplicate_conflict_and_revision_are_fenced(runtime):
    await plan(runtime, [text_call("I think so.", "finish")])
    headers, command = token(), message()
    async with client_for(runtime) as client:
        async with client.stream("POST", "/chat/turns", headers=headers, json=command) as response:
            iterator = events(response)
            await generating(runtime, writers=1)
            duplicate = await client.post("/chat/turns", headers=headers, json=command)
            assert duplicate.status_code == 409
            assert duplicate.json()["error"]["code"] == "reply_pending"
            conflict = await client.post(
                "/chat/turns", headers=headers, json={**command, "message": "Different message"}
            )
            assert conflict.status_code == 409
            assert conflict.json()["error"]["code"] == "request_conflict"
            await release(runtime, "finish")
            _ = [item async for item in iterator]
        stale = await client.post(
            "/chat/turns", headers=headers, json=message("Another thought", 0)
        )
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "revision_conflict"
    seen = await state(runtime)
    assert len(seen["requests"]) == len(seen["plan_requests"]) == 1


@pytest.mark.parametrize("stage", ["planner", "writer"])
async def test_stop_leaves_no_text_retry_replaces_reply_and_stale_stop_is_fenced(runtime, stage):
    first = plan_call({"none": True}, "first") if stage == "planner" else None
    await plan(
        runtime,
        [first or text_call("A strong start.", "first"), text_call("A better answer.", "second")],
    )
    headers, command = token(), message()
    async with client_for(runtime) as client:
        async with client.stream("POST", "/chat/turns", headers=headers, json=command) as response:
            iterator = events(response)
            await generating(runtime, planners=1, writers=int(stage == "writer"))
            snapshot = await current(client, headers)
            stop = await client.post(
                "/chat/cancel",
                headers=headers,
                json={
                    "request_id": command["request_id"],
                    "expected_revision": snapshot["revision"],
                },
            )
            assert stop.status_code == 200, stop.text
            stopped = await current(client, headers)
            reply = stopped["exchanges"][0]["reply"]
            assert reply["status"] == "stopped" and reply["text"] == ""
            await release(runtime, "first")
            if stage == "writer":
                # The stopped attempt still ends its own stream, without the text it had.
                assert not any(name == "delta" for name, _ in [item async for item in iterator])
        retry = retry_of(command, stopped)
        writers = len((await state(runtime))["requests"]) + 1
        async with client.stream("POST", "/chat/turns", headers=headers, json=retry) as response:
            iterator = events(response)
            await generating(runtime, writers=writers)
            active = await current(client, headers)
            await client.post(
                "/chat/cancel",
                headers=headers,
                json={"request_id": command["request_id"], "expected_revision": active["revision"]},
            )
            assert await current(client, headers) == active
            assert active["exchanges"][0]["reply"]["id"] == retry["request_id"]
            assert active["exchanges"][0]["reply"]["status"] == "writing"
            await release(runtime, "second")
            result = settled([item async for item in iterator])
        assert len(result["exchanges"]) == 1
        assert result["exchanges"][0]["message"] == command["message"]
        assert result["exchanges"][0]["reply"]["text"] == "A better answer."


async def test_disconnect_reconciles_without_regeneration(runtime):
    await plan(runtime, [text_call("First sentence.", "blocked")])
    headers, command = token(), message()
    async with client_for(runtime) as client:
        async with client.stream("POST", "/chat/turns", headers=headers, json=command):
            await generating(runtime, writers=1)
        async with asyncio.timeout(10):
            while True:
                snapshot = await current(client, headers)
                if snapshot["exchanges"][0]["reply"]["status"] != "writing":
                    break
                await asyncio.sleep(0.05)
        await release(runtime, "blocked")
        reply = snapshot["exchanges"][0]["reply"]
        assert (reply["status"], reply["reason"], reply["text"]) == (
            "interrupted",
            "disconnected",
            "",
        )
        assert await current(client, headers) == snapshot
        assert len((await state(runtime))["requests"]) == 1


async def test_fragmented_streams_and_a_usage_only_packet_are_reassembled(runtime):
    brunson = {
        "queries": [
            {
                "id": "a",
                "rows": "player_games",
                "where": ["player=='Brunson'"],
                "select": {"points": "sum(points)"},
            }
        ]
    }

    def pieces(text):
        middle = len(text) // 2
        return [
            {"data": packet(text[:middle]), "fragment_bytes": 1},
            {"data": packet(text[middle:]), "fragment_bytes": 2},
            {"data": packet(finish="stop")},
            {"data": {"choices": [], "usage": {"prompt_tokens": 10, "cost": 0.0002}}},
            {"data": "[DONE]"},
        ]

    await plan(
        runtime,
        [
            {"stage": "planner", "steps": pieces(json.dumps(brunson))},
            {"steps": pieces("Brunson\u2019s total is {a.points} \U0001f525.")},
        ],
    )
    async with client_for(runtime) as client:
        answer, _ = await exchange(client, token(), "How many points does Brunson have?")
    assert answer == "Brunson\u2019s total is 50 \U0001f525."
    # Both calls reported their cost, so nothing stays reserved.
    assert await ledger(runtime) == pytest.approx(0.0004)


async def test_old_public_records_are_retired_in_production_profile(runtime):
    async with client_for(runtime) as client:
        for path in (
            "/games",
            "/players",
            "/teams",
            "/reports",
            "/analysis",
            "/api/games",
            "/api/reports",
        ):
            response = await client.get(path)
            assert response.status_code in (404, 405, 410), (
                path,
                response.status_code,
                response.text,
            )


async def test_first_send_lost_after_acceptance_reconciles_without_duplicate(runtime):
    await plan(runtime, [text_call("We had a shot.", "finish")])
    headers, command = token(), message()
    async with client_for(runtime) as client:
        async with client.stream("POST", "/chat/turns", headers=headers, json=command) as response:
            iterator = events(response)
            async with asyncio.timeout(10):
                while (await anext(iterator))[0] != "accepted":
                    pass
        await release(runtime, "finish")
        async with asyncio.timeout(10):
            while True:
                snapshot = await current(client, headers)
                if snapshot["exchanges"][0]["reply"]["status"] != "writing":
                    break
                await asyncio.sleep(0.05)
        assert len(snapshot["exchanges"]) == 1
        assert snapshot["exchanges"][0]["id"] == command["request_id"]
        assert len((await state(runtime))["requests"]) <= 1


async def test_completion_before_stop_remains_complete(runtime):
    await plan(runtime, [text_call("That team could compete.")])
    headers, command = token(), message()
    async with client_for(runtime) as client:
        completed = settled(await turn(client, headers, command))
        assert completed["exchanges"][0]["reply"]["status"] == "complete"
        await client.post(
            "/chat/cancel",
            headers=headers,
            json={"request_id": command["request_id"], "expected_revision": completed["revision"]},
        )
        assert await current(client, headers) == completed


@pytest.mark.parametrize("overrides", [{"AI_API_KEY": ""}, {"AI_BASE_URL": ""}])
async def test_missing_credentials_are_not_mock_success(tmp_path, overrides):
    runtime = ConversationRuntime(tmp_path, overrides=overrides)
    try:
        await runtime.start()
        async with client_for(runtime) as client:
            ready = await client.get("/health/ready")
            assert ready.json()["chat"]["provider"] == "disabled"
            response = await client.post("/chat/turns", headers=token(), json=message())
            assert "interrupted" in response.text and "event: delta" not in response.text
            seen = await state(runtime)
            assert not seen["requests"] and not seen["plan_requests"]
    finally:
        await runtime.stop()


async def test_budget_cutoff_prevents_provider_call(tmp_path):
    runtime = ConversationRuntime(tmp_path, overrides={"OPENROUTER_MONTHLY_CUTOFF_USD": "0.001"})
    try:
        await runtime.start()
        async with client_for(runtime) as client:
            reply = settled(await turn(client, token(), message()))["exchanges"][0]["reply"]
            assert (reply["status"], reply.get("reason")) == ("interrupted", "budget")
            seen = await state(runtime)
            assert not seen["requests"] and not seen["plan_requests"]
    finally:
        await runtime.stop()


async def test_unknown_usage_remains_charged(runtime):
    await plan(
        runtime,
        [
            {
                "steps": [
                    {"data": packet("A partial answer.")},
                    {"data": packet(finish="stop")},
                    {"data": "[DONE]"},
                ]
            }
        ],
    )
    async with client_for(runtime) as client:
        await turn(client, token(), message())
    assert await ledger(runtime) > 0


async def test_cancelled_provider_call_remains_charged(runtime):
    await plan(runtime, [text_call("A partial answer.", "finish")])
    headers, command = token(), message()
    async with client_for(runtime) as client:
        async with client.stream("POST", "/chat/turns", headers=headers, json=command):
            await generating(runtime, writers=1)
            revision = (await current(client, headers))["revision"]
            stopped = await client.post(
                "/chat/cancel",
                headers=headers,
                json={"request_id": command["request_id"], "expected_revision": revision},
            )
            assert stopped.status_code == 200
            await release(runtime, "finish")
    assert await ledger(runtime) > 0
