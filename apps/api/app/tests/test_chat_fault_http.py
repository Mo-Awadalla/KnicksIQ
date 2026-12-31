"""Provider, Redis and database faults through the real HTTP app."""

import asyncio

import pytest
from app.tests.support.chat_client import (
    client_for,
    current,
    events,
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
from app.tests.support.conversation_runtime import ConversationRuntime, database_command

__all__ = ["runtime"]


async def test_invalid_store_configuration_does_not_hide_archive_readiness(tmp_path):
    service = ConversationRuntime(tmp_path, overrides={"REDIS_URL": "missing-scheme"})
    try:
        await service.start()
        async with client_for(service) as client:
            ready = await client.get("/health/ready")
            assert ready.status_code == 200 and ready.json()["data_version"]
            assert ready.json()["chat"]["store"] == "unavailable"
            assert (await client.get("/chat/current", headers=token())).status_code == 503
            response = await client.post("/chat/turns", headers=token(), json=message())
            assert response.status_code == 503
    finally:
        await service.stop()


async def test_readiness_reports_chat_loss_separately_from_data(runtime):
    async with client_for(runtime, 10) as client:
        healthy = await client.get("/health/ready")
        assert healthy.json()["chat"] == {"store": "ok", "provider": "configured"}
        async with asyncio.timeout(5):
            await runtime.proxy.stop()
        unavailable = await client.get("/health/ready")
        assert unavailable.status_code == 200
        assert unavailable.json()["data_version"] == healthy.json()["data_version"]
        assert unavailable.json()["chat"]["store"] == "unavailable"
        assert (await client.get("/health/live")).status_code == 200
    seen = await state(runtime)
    assert not seen["requests"] and not seen["plan_requests"]


@pytest.mark.parametrize(
    ("delay", "status", "reason"),
    [(0.4, "complete", None), (1.5, "interrupted", "unavailable")],
)
async def test_budget_redis_latency_is_distinct_from_cutoff(runtime, delay, status, reason):
    runtime.proxy.budget_delay = delay
    await plan(runtime, [text_call("I'd give the bench more run.")])
    async with client_for(runtime, 15) as client:
        reply = settled(await turn(client, token(), message()))["exchanges"][0]["reply"]
    assert (reply["status"], reply.get("reason")) == (status, reason)
    seen = await state(runtime)
    expected = 1 if status == "complete" else 0
    assert len(seen["requests"]) == len(seen["plan_requests"]) == expected


async def test_lost_terminal_ack_requires_recovery_then_replays(runtime):
    await plan(runtime, [text_call("That team had a real chance.", "finish")])
    headers, command = token(), message()
    async with client_for(runtime, 30) as client:
        async with client.stream("POST", "/chat/turns", headers=headers, json=command) as response:
            assert response.status_code == 200
            items = []

            async def watch():
                async for item in events(response):
                    items.append(item)

            pending = asyncio.create_task(watch())
            await generating(runtime, writers=1)
            before = await current(client, headers)
            assert before["exchanges"][0]["reply"]["status"] == "writing"
            runtime.proxy.arm_terminal_response_loss(headers["X-Chat-Token"])
            await release(runtime, "finish")
            async with asyncio.timeout(10):
                await runtime.proxy.fired.wait()
            read_task = asyncio.create_task(client.get("/chat/current", headers=headers))
            async with asyncio.timeout(10):
                await runtime.proxy.reads_held.wait()
            assert not read_task.done()
            async with asyncio.timeout(20):
                await pending
            assert [name for name, _ in items] == ["accepted", "checking", "delta", "recovery"]
            assert items[-1][1]["code"] == "outcome_unknown"
            assert said(items) == "That team had a real chance."
            runtime.proxy.release()
            read_response = await read_task
            assert read_response.status_code == 200, read_response.text
        public_only(items)
        canonical = await current(client, headers)
        reply = canonical["exchanges"][0]["reply"]
        assert (reply["status"], reply["text"]) == ("complete", said(items))
        assert canonical["revision"] > before["revision"]
        replay = await turn(client, headers, command)
        assert [name for name, _ in replay] == ["settled"] and settled(replay) == canonical
        assert len((await state(runtime))["requests"]) == 1


async def test_expired_owner_cannot_publish_or_overwrite_retry(runtime):
    await plan(
        runtime, [text_call("Stale owner returns.", "old"), text_call("A fresh answer.", "retry")]
    )
    headers, command = token(), message()
    async with client_for(runtime, 30) as client:
        async with client.stream("POST", "/chat/turns", headers=headers, json=command) as response:
            assert response.status_code == 200
            old_events = events(response)
            await generating(runtime, writers=1)
            await runtime.proxy.expire_lease(headers["X-Chat-Token"])
            async with asyncio.timeout(10):
                while True:
                    orphan = await current(client, headers)
                    reply = orphan["exchanges"][0]["reply"]
                    if reply["status"] != "writing":
                        break
                    await asyncio.sleep(0.05)
            assert (reply["status"], reply["reason"], reply["text"]) == (
                "interrupted",
                "expired",
                "",
            )
            retry = retry_of(command, orphan)
            async with client.stream(
                "POST", "/chat/turns", headers=headers, json=retry
            ) as retry_response:
                assert retry_response.status_code == 200
                await generating(runtime, writers=2)
                active = await current(client, headers)
                assert active["exchanges"][0]["reply"]["id"] == retry["request_id"]
                await release(runtime, "old")
                async with asyncio.timeout(10):
                    old_items = [item async for item in old_events]
                assert [name for name, _ in old_items] == ["accepted", "checking", "recovery"]
                assert old_items[-1][1]["code"] == "fenced"
                assert await current(client, headers) == active
                await release(runtime, "retry")
                result = settled([item async for item in events(retry_response)])
            assert len(result["exchanges"]) == 1
            reply = result["exchanges"][0]["reply"]
            assert reply["id"] == retry["request_id"]
            assert (reply["status"], reply["text"]) == ("complete", "A fresh answer.")
            assert await current(client, headers) == result
            assert len((await state(runtime))["requests"]) == 2


BROKEN = {
    "disconnect": {"steps": [{"data": packet("Brunson scored")}], "truncate": True},
    "disconnect_after_finish": {
        "steps": [{"data": packet("A partial sentence.")}, {"data": packet(finish="stop")}],
        "truncate": True,
    },
    "bad_chunk": {"steps": [{"data": packet("Brunson")}, {"raw": "data: not-json\n\n"}]},
    "error_chunk": {"steps": [{"data": {"error": {"message": "private upstream detail"}}}]},
    "no_finish": {"steps": [{"data": packet("Brunson is")}, {"data": "[DONE]"}]},
    "rate_limited": {"status": 429},
}


@pytest.mark.parametrize("stage", ["planner", "writer"])
@pytest.mark.parametrize("fault", BROKEN)
async def test_a_broken_provider_stream_shows_nothing_and_can_be_retried(runtime, stage, fault):
    await plan(
        runtime, [{"stage": stage, **BROKEN[fault]}, text_call("The bench gives them a chance.")]
    )
    headers, command = token(), message()
    async with client_for(runtime) as client:
        items = await turn(client, headers, command)
        public_only(items)
        assert [name for name, _ in items] == ["accepted", "checking", "settled"]
        saved = settled(items)
        reply = saved["exchanges"][0]["reply"]
        assert (reply["status"], reply["reason"], reply["text"]) == (
            "interrupted",
            "unavailable",
            "",
        )
        seen = await state(runtime)
        assert len(seen["plan_requests"]) == 1
        assert len(seen["requests"]) == (1 if stage == "writer" else 0)
        # The provider may have billed the broken call, so its reservation stays.
        assert await ledger(runtime) > 0
        finished = settled(await turn(client, headers, retry_of(command, saved)))
    assert len(finished["exchanges"]) == 1
    assert finished["exchanges"][0]["reply"]["text"] == "The bench gives them a chance."


@pytest.mark.parametrize("stage", ["planner", "writer"])
@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"ANALYST_DEADLINE_SECONDS": "4"}, "deadline"),
        ({"AI_REQUEST_TIMEOUT_SECONDS": "0.5"}, "unavailable"),
    ],
)
async def test_a_silent_provider_ends_the_turn_in_time(tmp_path, stage, overrides, reason):
    service = ConversationRuntime(tmp_path, overrides=overrides)
    try:
        await service.start()
        await plan(service, [{"stage": stage, "steps": [{"gate": "silent"}]}])
        async with client_for(service, 8) as client:
            items = await turn(client, token(), message())
        await release(service, "silent")
        assert not said(items)
        reply = settled(items)["exchanges"][0]["reply"]
        assert (reply["status"], reply["reason"], reply["text"]) == ("interrupted", reason, "")
    finally:
        await service.stop()


async def test_spending_cutoff_between_the_two_calls_stops_the_turn(tmp_path):
    # Room for one unsettled call. The plan's cost is never reported, so it stays reserved.
    service = ConversationRuntime(tmp_path, overrides={"OPENROUTER_MONTHLY_CUTOFF_USD": "0.015"})
    try:
        await service.start()
        await plan(service, [plan_call({"none": True}), text_call("Never requested.")])
        async with client_for(service) as client:
            items = await turn(client, token(), message())
        reply = settled(items)["exchanges"][0]["reply"]
        assert (reply["status"], reply["reason"], reply["text"]) == ("interrupted", "budget", "")
        seen = await state(service)
        assert len(seen["plan_requests"]) == 1 and not seen["requests"]
        assert await ledger(service) == pytest.approx(0.01)
    finally:
        await service.stop()


async def test_database_outage_is_unavailable_and_the_same_message_recovers(runtime):
    if runtime.owned_database is None:
        pytest.skip("A database outage needs PostgreSQL")
    name = runtime.owned_database
    await plan(runtime, [text_call("Good spacing wins.")])
    headers, command = token(), message()
    async with client_for(runtime) as client:
        await database_command(
            runtime.base_database_url, f'ALTER DATABASE "{name}" WITH ALLOW_CONNECTIONS false'
        )
        try:
            await database_command(
                runtime.base_database_url,
                f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='{name}'",
            )
            items = await turn(client, headers, command)
        finally:
            await database_command(
                runtime.base_database_url, f'ALTER DATABASE "{name}" WITH ALLOW_CONNECTIONS true'
            )
        public_only(items)
        saved = settled(items)
        reply = saved["exchanges"][0]["reply"]
        assert (reply["status"], reply["reason"], reply["text"]) == (
            "interrupted",
            "unavailable",
            "",
        )
        seen = await state(runtime)
        assert not seen["plan_requests"] and not seen["requests"]
        finished = settled(await turn(client, headers, retry_of(command, saved)))
    assert finished["exchanges"][0]["reply"]["text"] == "Good spacing wins."
