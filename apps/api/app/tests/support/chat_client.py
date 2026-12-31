from __future__ import annotations

import asyncio
import json
import secrets
import uuid
from datetime import UTC, datetime

import httpx
import pytest
from app.tests.support.conversation_runtime import ConversationRuntime
from redis.asyncio import Redis


def packet(text=None, *, finish=None):
    delta = {} if text is None else {"content": text}
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def text_call(text, gate=None):
    steps = [{"data": packet(text)}]
    if gate:
        steps.append({"gate": gate})
    steps += [{"data": packet(finish="stop")}, {"data": "[DONE]"}]
    return {"steps": steps}


def plan_call(reply, gate=None):
    """Answer the next calculation-plan request."""
    return {"stage": "planner", **text_call(json.dumps(reply), gate)}


def client_for(runtime, timeout=20):
    return httpx.AsyncClient(
        base_url=runtime.base_url, timeout=timeout, headers={"X-Forwarded-Proto": "https"}
    )


def message(text="What exactly is a fast break?", revision=0):
    return {
        "kind": "message",
        "request_id": str(uuid.uuid4()),
        "expected_revision": revision,
        "message": text,
    }


def retry_of(command, snapshot):
    return {
        "kind": "retry",
        "request_id": str(uuid.uuid4()),
        "expected_revision": snapshot["revision"],
        "exchange_id": command["request_id"],
    }


def token():
    return {"X-Chat-Token": secrets.token_urlsafe(32)}


@pytest.fixture
async def runtime(tmp_path):
    service = ConversationRuntime(tmp_path)
    try:
        yield await service.start()
    finally:
        await service.stop()


async def plan(runtime, calls):
    async with httpx.AsyncClient(
        base_url=runtime.upstream_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        response = await client.post("/__control__/plan", json={"calls": calls})
        response.raise_for_status()


async def state(runtime):
    async with httpx.AsyncClient(
        base_url=runtime.upstream_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        response = await client.get("/__control__/state")
        response.raise_for_status()
        return response.json()


async def generating(runtime, *, writers=0, planners=0):
    """Wait until that many requests of a stage arrived and the last is still being answered."""
    async with asyncio.timeout(10):
        while True:
            seen = await state(runtime)
            if (
                seen["active"]
                and len(seen["requests"]) >= writers
                and len(seen["plan_requests"]) >= planners
            ):
                return seen
            await asyncio.sleep(0.02)


async def release(runtime, gate):
    async with httpx.AsyncClient(
        base_url=runtime.upstream_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        response = await client.post("/__control__/release", json={"gate": gate})
        response.raise_for_status()


async def events(response):
    event = None
    data = []
    async for line in response.aiter_lines():
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].strip())
        elif not line and data:
            payload = json.loads("\n".join(data))
            yield event or payload.get("type"), payload
            event, data = None, []


async def turn(client, headers, command):
    async with client.stream("POST", "/chat/turns", headers=headers, json=command) as response:
        assert response.status_code == 200, await response.aread()
        return [item async for item in events(response)]


async def current(client, headers):
    response = await client.get("/chat/current", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def settled(items):
    return next(payload["snapshot"] for name, payload in items if name == "settled")


def said(items):
    """Everything a watching fan was shown."""
    return "".join(payload["text"] for name, payload in items if name == "delta")


def public_only(items):
    allowed = {
        "accepted": {"request_id", "exchange_id", "revision"},
        "checking": {"request_id"},
        "delta": {"request_id", "text"},
        "settled": {"request_id", "snapshot"},
        "recovery": {"request_id", "code", "retryable"},
    }
    for name, payload in items:
        assert name in allowed
        assert set(payload) <= allowed[name] | {"type"}
        if name == "settled":
            snap = payload["snapshot"]
            assert set(snap) == {"revision", "exchanges"}
            for exchange in snap["exchanges"]:
                assert set(exchange) == {"id", "message", "reply"}
                assert set(exchange["reply"]) <= {"id", "text", "status", "reason"}


async def exchange(client, headers, question, revision=0):
    """One completed turn. The stream, the saved chat and a replay must all agree."""
    command = message(question, revision)
    items = await turn(client, headers, command)
    public_only(items)
    saved = await current(client, headers)
    assert saved == settled(items)
    reply = saved["exchanges"][-1]["reply"]
    assert reply["status"] == "complete", reply
    assert reply["text"] == said(items)
    assert [name for name, _ in items] == ["accepted", "checking", "delta", "settled"]
    replay = await turn(client, headers, command)
    assert [name for name, _ in replay] == ["settled"] and settled(replay) == saved
    return reply["text"], saved["revision"]


async def ledger(runtime):
    redis = Redis(unix_socket_path=runtime.redis_socket)
    try:
        value = await redis.get(f"ai-budget:{datetime.now(UTC):%Y-%m}")
        return float(value or 0)
    finally:
        await redis.aclose()
