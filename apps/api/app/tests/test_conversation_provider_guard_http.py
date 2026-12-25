"""Real loopback streaming attempts must share the durable evaluation budget.

Failure cases cover missing binding, rejected wire payloads, redirects, untrusted
client transports, incomplete usage, cancellation, early close and concurrent
claims. Fixture text and token counts are synthetic, never quality evidence.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
from contextlib import aclosing
from dataclasses import replace
from http.server import ThreadingHTTPServer

import httpx
import pytest
from app.conversation.persona import LOOKUP_TOOL
from app.conversation.provider import (
    Completion,
    ProviderConfig,
    ProviderError,
    request_body,
    stream_completion,
)
from app.evaluation import provider_guard
from app.evaluation.attempt_ledger import LedgerError
from app.evaluation.provider_guard import RunBinding, build_guard
from app.evaluation.spend_bound import (
    COMPLETION_NANO_USD_PER_TOKEN,
    ELIGIBLE_PROVIDER_TAGS,
    MAX_COMPLETION_TOKENS,
    MODEL_CONTEXT_TOKENS,
    PROMPT_NANO_USD_PER_TOKEN,
    PROVIDER_MODEL,
    SpendBound,
)
from app.tests.support.conversation_stream import StreamingUpstream

USAGE = {"prompt_tokens": 80, "completion_tokens": 4, "total_tokens": 84}


def _packet(*, content=None, finish=None, usage=None):
    packet = {"choices": [{"delta": {}, "finish_reason": finish}]}
    if content is not None:
        packet["choices"][0]["delta"]["content"] = content
    if usage is not None:
        packet["usage"] = usage
    return {"data": packet}


def _complete(usage=USAGE):
    return [
        _packet(content="Fixture answer"),
        _packet(finish="stop"),
        {"data": {"choices": [], "usage": usage}},
        {"data": "[DONE]"},
    ]


@pytest.fixture
def upstream():
    source = StreamingUpstream()
    raw_requests = []
    base_handler = source.handler()

    class Handler(base_handler):
        def read_body(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            raw_requests.append(raw)
            return json.loads(raw)

        def parse_request(self):
            if not base_handler.parse_request(self):
                return False
            if self.path != "/redirect/chat/completions":
                return True
            self.read_body()
            self.send_response(307)
            self.send_header("Location", "/v1/chat/completions")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield source, f"http://127.0.0.1:{server.server_port}/v1", raw_requests
    finally:
        for gate in source.gates.values():
            gate.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture(autouse=True)
def isolated_guard(monkeypatch):
    monkeypatch.setattr(provider_guard, "_guard", None)
    monkeypatch.delenv(provider_guard.ENV_CONFIG, raising=False)
    monkeypatch.delenv(provider_guard.ENV_CONFIG_SHA256, raising=False)


def _guard(tmp_path, monkeypatch, origin, *, attempts=720, one_reservation=False):
    spend = SpendBound(
        max_total_nano_usd=2_000_000_000,
        model_context_tokens=MODEL_CONTEXT_TOKENS,
        max_completion_tokens=MAX_COMPLETION_TOKENS,
        prompt_nano_usd_per_token=PROMPT_NANO_USD_PER_TOKEN,
        completion_nano_usd_per_token=COMPLETION_NANO_USD_PER_TOKEN,
        provider_tags=ELIGIBLE_PROVIDER_TAGS,
        pricing_sha256="1" * 64,
        endpoints_sha256="2" * 64,
    )
    if one_reservation:
        spend = replace(spend, max_total_nano_usd=spend.reservation_nano_usd)
    binding = RunBinding(
        run_id="streaming-proof",
        approval_sha256="a" * 64,
        identity_sha256="b" * 64,
        candidate={"commit": "c" * 40, "source_sha256": "d" * 64, "dirty": False},
        labels_sha256="e" * 64,
        case_count=120,
        provider_base_url=origin,
        provider_model=PROVIDER_MODEL,
        reasoning_effort="none",
        max_provider_requests=attempts,
        ledger_path=str(tmp_path / "attempts.jsonl"),
        scope="local_fake",
        proof_public_key="f" * 64,
        spend_bound=spend,
    )
    guard = build_guard(binding)
    guard.record_claim()
    monkeypatch.setattr(provider_guard, "_guard", guard)
    return guard


def _request(origin):
    config = ProviderConfig(origin, "local-fixture-key", PROVIDER_MODEL, None, 1200)
    return config, request_body(
        replace(config, base_url="https://openrouter.ai/api/v1"),
        [{"role": "system", "content": "Fixture policy"}, {"role": "user", "content": "Hi"}],
        None,
    )


async def _consume(client, config, body):
    completion = Completion()
    text = "".join([part async for part in stream_completion(client, config, body, completion)])
    return text, completion


async def test_guard_admits_exact_wire_and_settles_terminal_usage(tmp_path, monkeypatch, upstream):
    source, origin, requests = upstream
    source.plan([{"steps": _complete()}])
    guard = _guard(tmp_path, monkeypatch, origin)
    config, body = _request(origin)
    async with httpx.AsyncClient(trust_env=False) as client:
        text, completion = await _consume(client, config, body)
    assert text == "Fixture answer"
    assert completion.terminal_received
    state = guard.ledger.snapshot()
    assert len(state.attempts) == 1
    assert state.attempts[0].stage == "chat"
    assert state.attempts[0].request_sha256 == hashlib.sha256(requests[0]).hexdigest()
    assert (
        state.upper_cost_nano_usd
        == 80 * PROMPT_NANO_USD_PER_TOKEN + 4 * COMPLETION_NANO_USD_PER_TOKEN
    )
    wire = json.loads(requests[0])
    assert wire["provider"] == guard.binding.spend_bound.provider_preferences()
    assert wire["reasoning"] == {"effort": "none"}
    assert wire["stream_options"] == {"include_usage": True}
    assert wire["usage"] == {"include": True}


@pytest.mark.parametrize(
    "metadata",
    [
        {"cost": 5.9700000000000004e-06},
        {"cost_details": {"upstream_inference_cost": None}},
        {"completion_tokens_details": {"image_tokens": 0, "audio_tokens": None}},
        {"prompt_tokens_details": {"image_tokens": 0, "video_tokens": None}},
        {"server_tool_use_details": {"tool_calls_executed": 0, "web_search_requests": None}},
        {"cost_details": {"upstream_inference_request_cost": 0, "server_tool_cost": None}},
        {
            "cost_details": {
                "upstream_inference_cost": None,
                "upstream_inference_prompt_cost": 4.050000000000001e-06,
                "upstream_inference_completions_cost": 1.92e-06,
            },
        },
    ],
)
async def test_nonbillable_metadata_does_not_consume_the_next_question(
    tmp_path, monkeypatch, upstream, metadata
):
    source, origin, requests = upstream
    usage = {"prompt_tokens": 81, "completion_tokens": 4, "total_tokens": 85, "cost": 0.00000597}
    source.plan([{"steps": _complete(usage | metadata)}, {"steps": _complete()}])
    guard = _guard(tmp_path, monkeypatch, origin)
    config, body = _request(origin)
    async with httpx.AsyncClient(trust_env=False) as client:
        await _consume(client, config, body)
        await _consume(client, config, body)
    state = guard.ledger.snapshot()
    assert len(requests) == len(state.settlements) == 2
    assert state.upper_cost_nano_usd == 5970 + 5920


async def test_null_finish_placeholder_precedes_one_final_usage(tmp_path, monkeypatch, upstream):
    source, origin, _ = upstream
    steps = _complete()
    steps[1]["data"]["usage"] = None
    source.plan([{"steps": steps}])
    guard = _guard(tmp_path, monkeypatch, origin)
    config, body = _request(origin)
    async with httpx.AsyncClient(trust_env=False) as client:
        text, completion = await _consume(client, config, body)
    assert text == "Fixture answer" and completion.terminal_received
    assert guard.ledger.snapshot().upper_cost_nano_usd == 5920


@pytest.mark.parametrize("failure", ["unbound", "model", "origin", "payload", "ledger"])
async def test_guard_failures_stop_before_http(tmp_path, monkeypatch, upstream, failure):
    source, origin, requests = upstream
    source.plan([{"steps": _complete()}])
    guard = _guard(tmp_path, monkeypatch, origin)
    config, body = _request(origin)
    if failure == "unbound":
        monkeypatch.setattr(provider_guard, "_guard", None)
        monkeypatch.setenv(provider_guard.ENV_CONFIG, "fixture-binding")
    elif failure == "model":
        config = replace(config, model="unapproved")
    elif failure == "origin":
        config = replace(config, base_url=origin + "/other")
    elif failure == "payload":
        body["plugins"] = [{"id": "web"}]
    else:
        guard.ledger.path.write_text("broken ledger fixture\n")
    async with httpx.AsyncClient(trust_env=False) as client:
        with pytest.raises(ProviderError) as error:
            await _consume(client, config, body)
    assert error.value.kind == "guard"
    assert "Fixture policy" not in str(error.value)
    assert requests == []


@pytest.mark.parametrize(
    "steps,status",
    [
        (_complete()[:-1], 200),
        (_complete({"prompt_tokens": True, "completion_tokens": 4}), 200),
        (_complete({"cost": 0}), 200),
        (_complete(USAGE | {"cost": 0.000005921}), 200),
        (_complete(USAGE | {"completion_tokens_details": {"image_tokens": 1}}), 200),
        (_complete(USAGE | {"server_tool_use_details": {"web_search_requests": 1}}), 200),
        (_complete(USAGE | {"cost_details": {"upstream_inference_request_cost": 0.001}}), 200),
        (_complete(USAGE | {"cost_details": {"server_tool_cost": 0.1}}), 200),
        (_complete(USAGE | {"deferred_tools_details": {"turns": 2}}), 200),
        (_complete({"prompt_tokens": 80, "completion_tokens": 1201}), 200),
        (_complete({"prompt_tokens": 80, "completion_tokens": 4, "total_tokens": 1}), 200),
        (_complete(None), 200),
        (
            [_packet(content="partial", usage=USAGE), _packet(finish="stop"), {"data": "[DONE]"}],
            200,
        ),
        (_complete()[:-1] + [{"data": {"choices": [], "usage": None}}, {"data": "[DONE]"}], 200),
        (_complete()[:-1] + [{"data": {"choices": [], "usage": USAGE}}, {"data": "[DONE]"}], 200),
        (
            [
                _packet(content="no finish"),
                {"data": {"choices": [], "usage": USAGE}},
                {"data": "[DONE]"},
            ],
            200,
        ),
        (_complete()[:-1] + [{"data": {"error": {"message": "fixture"}}}], 200),
        ([{"raw": "data: invalid-json\n\n"}], 200),
        ([], 500),
    ],
)
async def test_uncertain_streams_keep_full_reservation(
    tmp_path, monkeypatch, upstream, steps, status
):
    source, origin, requests = upstream
    source.plan([{"steps": steps, "status": status}])
    guard = _guard(tmp_path, monkeypatch, origin)
    config, body = _request(origin)
    async with httpx.AsyncClient(trust_env=False) as client:
        try:
            await _consume(client, config, body)
        except ProviderError:
            pass
    assert len(requests) == 1
    state = guard.ledger.snapshot()
    assert len(state.attempts) == 1
    assert not state.settlements
    assert state.upper_cost_nano_usd == guard.binding.spend_bound.reservation_nano_usd


@pytest.mark.parametrize("cancel", [False, True])
async def test_early_exit_and_cancellation_keep_reservation(
    tmp_path, monkeypatch, upstream, cancel
):
    source, origin, requests = upstream
    source.plan(
        [{"steps": [_packet(content="partial", usage=USAGE), {"gate": "hold"}] + _complete()[1:]}]
    )
    guard = _guard(tmp_path, monkeypatch, origin)
    config, body = _request(origin)
    async with httpx.AsyncClient(trust_env=False) as client:
        async with aclosing(stream_completion(client, config, body, Completion())) as stream:
            assert await anext(stream) == "partial"
            if cancel:
                pending = asyncio.create_task(anext(stream))
                await asyncio.sleep(0)
                pending.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await pending
    assert len(requests) == 1
    assert (
        guard.ledger.snapshot().upper_cost_nano_usd
        == guard.binding.spend_bound.reservation_nano_usd
    )
    assert not guard.ledger.snapshot().settlements


async def test_redirect_is_not_followed_even_when_caller_enables_it(
    tmp_path, monkeypatch, upstream
):
    source, origin, requests = upstream
    redirect_origin = origin.removesuffix("/v1") + "/redirect"
    source.plan([{"steps": _complete()}])
    guard = _guard(tmp_path, monkeypatch, redirect_origin)
    config, body = _request(redirect_origin)
    async with httpx.AsyncClient(trust_env=False, follow_redirects=True) as client:
        with pytest.raises(ProviderError) as error:
            await _consume(client, config, body)
    assert error.value.status == 307
    assert len(requests) == 1
    assert source.snapshot()["requests"] == []
    assert guard.ledger.used == 1
    assert not guard.ledger.snapshot().settlements


async def test_guard_ignores_caller_transport_and_environment_proxy(
    tmp_path, monkeypatch, upstream
):
    source, origin, requests = upstream
    source.plan([{"steps": _complete()}])
    guard = _guard(tmp_path, monkeypatch, origin)
    config, body = _request(origin)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")

    async def forbidden(request):
        raise AssertionError("Caller retry/proxy transport must not carry guarded attempts")

    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as client:
        text, _ = await _consume(client, config, body)
    assert text == "Fixture answer"
    assert len(requests) == guard.ledger.used == 1


async def test_concurrent_streams_cannot_overdraw_single_reservation(
    tmp_path, monkeypatch, upstream
):
    source, origin, requests = upstream
    source.plan([{"steps": [_packet(content="partial"), {"gate": "hold"}]} for _ in range(8)])
    guard = _guard(tmp_path, monkeypatch, origin, one_reservation=True)
    config, body = _request(origin)
    async with httpx.AsyncClient(trust_env=False) as client:
        streams = [stream_completion(client, config, body, Completion()) for _ in range(8)]
        try:
            results = await asyncio.gather(
                *(anext(stream) for stream in streams), return_exceptions=True
            )
            assert results.count("partial") == 1
            assert sum(isinstance(result, ProviderError) for result in results) == 7
        finally:
            for stream in streams:
                await stream.aclose()
    assert len(requests) == guard.ledger.used == 1
    assert (
        guard.ledger.snapshot().upper_cost_nano_usd
        == guard.binding.spend_bound.reservation_nano_usd
    )


async def test_ordinary_production_keeps_original_body_and_client(upstream):
    source, origin, requests = upstream
    source.plan([{"steps": _complete()}])
    config, body = _request(origin)
    observed = []

    async def observe(request):
        observed.append(request.url.path)

    async with httpx.AsyncClient(trust_env=False, event_hooks={"request": [observe]}) as client:
        text, completion = await _consume(client, config, body)
    assert observed == ["/v1/chat/completions"]
    assert text == "Fixture answer"
    assert completion.terminal_received
    assert json.loads(requests[0]) == body
    assert body["provider"] == {
        "allow_fallbacks": True,
        "sort": "latency",
        "ignore": ["fireworks"],
    }
    assert body["usage"] == {"include": True}


async def test_tool_followup_and_attempt_limit_share_the_same_guard(
    tmp_path, monkeypatch, upstream
):
    source, origin, requests = upstream
    source.plan([{"steps": _complete()}, {"steps": _complete()}])
    guard = _guard(tmp_path, monkeypatch, origin, attempts=2)
    config, body = _request(origin)
    body = request_body(
        replace(config, base_url="https://openrouter.ai/api/v1"),
        body["messages"],
        [LOOKUP_TOOL],
    )
    async with httpx.AsyncClient(trust_env=False) as client:
        await _consume(client, config, body)
        body["messages"].extend(
            [
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_fixture",
                            "type": "function",
                            "function": {"name": "lookup", "arguments": '{"question":"Fixture?"}'},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "call_fixture", "content": '{"status":"found"}'},
            ]
        )
        await _consume(client, config, body)
        with pytest.raises(ProviderError) as error:
            await _consume(client, config, body)
    assert error.value.kind == "guard"
    assert len(requests) == guard.ledger.used == 2
    for raw in requests:
        sent = json.loads(raw)
        assert "parallel_tool_calls" not in sent
        assert sent["tools"] == [LOOKUP_TOOL] and sent["tool_choice"] == "auto"
    assert json.loads(requests[1])["messages"][-1]["role"] == "tool"
    assert len(guard.ledger.snapshot().settlements) == 2


async def test_transport_failure_keeps_admitted_reservation(tmp_path, monkeypatch):
    origin = "http://127.0.0.1:1/v1"
    guard = _guard(tmp_path, monkeypatch, origin)
    config, body = _request(origin)
    async with httpx.AsyncClient(trust_env=False, timeout=0.2) as client:
        with pytest.raises(ProviderError) as error:
            await _consume(client, config, body)
    assert error.value.kind == "transport"
    assert guard.ledger.used == 1
    assert (
        guard.ledger.snapshot().upper_cost_nano_usd
        == guard.binding.spend_bound.reservation_nano_usd
    )


async def test_settlement_failure_is_sanitized_and_keeps_reservation(
    tmp_path, monkeypatch, upstream
):
    source, origin, requests = upstream
    source.plan([{"steps": _complete()}])
    guard = _guard(tmp_path, monkeypatch, origin)
    config, body = _request(origin)

    def fail_settlement(seq, usage):
        raise LedgerError("synthetic raw payload must not escape")

    monkeypatch.setattr(guard, "settle", fail_settlement)
    async with httpx.AsyncClient(trust_env=False) as client:
        with pytest.raises(ProviderError) as error:
            await _consume(client, config, body)
    assert error.value.kind == "guard"
    assert "synthetic raw payload" not in str(error.value)
    assert len(requests) == guard.ledger.used == 1
    assert (
        guard.ledger.snapshot().upper_cost_nano_usd
        == guard.binding.spend_bound.reservation_nano_usd
    )
