"""Conservative context reservations and durable dollar accounting.

Failure modes are underestimated context charges, refund on malformed usage,
completion overrun, unpriced addons, expensive routing, concurrent overdraft,
restart resets, duplicate refunds and settlement of an unknown attempt.
These cases precede the ledger-spend implementation.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from app.evaluation.attempt_ledger import AttemptLedger, LedgerError, ProviderBudgetExhausted
from app.evaluation.ledger_state import LedgerBinding
from app.evaluation.spend_bound import PROVIDER_BASE_URL, PROVIDER_MODEL, SpendBound, SpendError


def _bound() -> SpendBound:
    return SpendBound.from_dict(
        {
            "max_total_nano_usd": 2_000_000_000,
            "model_context_tokens": 1_048_576,
            "max_completion_tokens": 1200,
            "prompt_nano_usd_per_token": 50,
            "completion_nano_usd_per_token": 480,
            "provider_tags": ["wafer/us"],
            "pricing_sha256": "1" * 64,
            "endpoints_sha256": "2" * 64,
        }
    )


def _request() -> dict:
    return {
        "model": PROVIDER_MODEL,
        "messages": [
            {"role": "system", "content": "Use the archive."},
            {"role": "user", "content": "Record?"},
        ],
        "max_tokens": 1200,
        "temperature": 0,
    }


def _ledger(path, bound: SpendBound | None = None) -> AttemptLedger:
    return AttemptLedger(
        path,
        binding=LedgerBinding(
            run_id="usd-proof",
            config_sha256="a" * 64,
            approval_sha256="b" * 64,
            max_attempts=720,
            model=PROVIDER_MODEL,
            base_url=PROVIDER_BASE_URL,
            spend_bound=bound or replace(_bound(), max_total_nano_usd=60_000_000),
        ),
    )


def _admit(ledger: AttemptLedger) -> int:
    return ledger.admit(
        stage="proof",
        model=PROVIDER_MODEL,
        base_url=PROVIDER_BASE_URL,
        request_sha256="c" * 64,
        output_limit=1200,
    )


def test_reservation_covers_the_entire_published_context_and_output():
    bound = _bound()
    assert bound.reservation_nano_usd == 53_004_800
    usage = bound.usage({"prompt_tokens": 8000, "completion_tokens": 1200}, output_limit=1200)
    assert usage is not None
    assert bound.charge(usage) == 976_000
    full = bound.usage({"prompt_tokens": 1_048_576, "completion_tokens": 1200}, output_limit=1200)
    assert full is not None
    assert bound.charge(full) == bound.reservation_nano_usd


@pytest.mark.parametrize(
    "usage",
    [
        None,
        {},
        {"prompt_tokens": -1, "completion_tokens": 1},
        {"prompt_tokens": True, "completion_tokens": 1},
        {"prompt_tokens": 1, "completion_tokens": 1201},
        {"prompt_tokens": 1_048_577, "completion_tokens": 1},
        {"prompt_tokens": 1.5, "completion_tokens": 1},
        {"cost": 0},
        {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.000000531},
        {"prompt_tokens": 1, "completion_tokens": 1, "cost": -1},
        {"prompt_tokens": 1, "completion_tokens": 1, "cost": True},
        {"prompt_tokens": 1, "completion_tokens": 1, "cost": float("nan")},
        {"prompt_tokens": 1, "completion_tokens": 1, "cost_details": {"web_search": 0.1}},
        {"prompt_tokens": 1, "completion_tokens": 1, "prompt_tokens_details": {"audio_tokens": 1}},
        {
            "prompt_tokens": 1,
            "completion_tokens": 1,
            "completion_tokens_details": {"reasoning_tokens": 1},
        },
        {"prompt_tokens": 1, "completion_tokens": 1, "unpriced_addon": 1},
        {"prompt_tokens": 1, "completion_tokens": 1, "cost": 10**400},
        {
            "prompt_tokens": 1,
            "completion_tokens": 1,
            "cost_details": {
                "upstream_inference_prompt_cost": 0.0000005,
                "upstream_inference_completions_cost": 0.0000005,
            },
        },
    ],
)
def test_unverified_usage_never_refunds_a_durable_reservation(tmp_path, usage):
    ledger = _ledger(tmp_path / "budget.jsonl")
    ledger.claim()
    seq = _admit(ledger)
    assert ledger.settle(seq, usage) is False
    restarted = _ledger(ledger.path)
    assert restarted.snapshot().upper_cost_nano_usd == 53_004_800
    with pytest.raises(ProviderBudgetExhausted):
        _admit(restarted)


def test_validated_usage_refunds_once_and_cannot_reopen_spent_headroom(tmp_path):
    ledger = _ledger(tmp_path / "budget.jsonl")
    ledger.claim()
    seq = _admit(ledger)
    with pytest.raises(ProviderBudgetExhausted):
        _admit(ledger)
    usage = {"prompt_tokens": 8000, "completion_tokens": 1200}
    assert ledger.settle(seq, usage) is True
    assert ledger.snapshot().upper_cost_nano_usd == 976_000
    assert ledger.settle(seq, usage) is False
    assert _admit(ledger) == 2
    assert ledger.snapshot().upper_cost_nano_usd == 53_980_800
    with pytest.raises(ProviderBudgetExhausted):
        _admit(ledger)
    with pytest.raises(LedgerError):
        ledger.settle(seq, {"prompt_tokens": 1, "completion_tokens": 1})


def test_exact_reservation_cap_admits_once_and_refuses_after_restart(tmp_path):
    bound = replace(_bound(), max_total_nano_usd=53_004_800)
    ledger = _ledger(tmp_path / "budget.jsonl", bound)
    ledger.claim()
    assert _admit(ledger) == 1
    with pytest.raises(ProviderBudgetExhausted):
        _admit(_ledger(ledger.path, bound))
    with pytest.raises(SpendError):
        replace(bound, max_total_nano_usd=53_004_799)


def test_concurrent_attempts_cannot_overdraw_the_dollar_cap(tmp_path):
    ledger = _ledger(tmp_path / "budget.jsonl")
    ledger.claim()

    def attempt(_):
        try:
            return _admit(ledger)
        except ProviderBudgetExhausted:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        admitted = list(pool.map(attempt, range(8)))
    assert [seq for seq in admitted if seq is not None] == [1]
    assert ledger.snapshot().upper_cost_nano_usd == 53_004_800
    assert _ledger(ledger.path).used == 1


def test_unknown_settlement_never_creates_spendable_credit(tmp_path):
    ledger = _ledger(tmp_path / "budget.jsonl")
    ledger.claim()
    with pytest.raises(LedgerError):
        ledger.settle(1, {"prompt_tokens": 1, "completion_tokens": 1})
    assert ledger.snapshot().upper_cost_nano_usd == 0
    assert _admit(ledger) == 1


def _stream_request(*, tools=False):
    from app.conversation.persona import LOOKUP_TOOL
    from app.conversation.provider import ProviderConfig, request_body

    return request_body(
        ProviderConfig(PROVIDER_BASE_URL, "unused", PROVIDER_MODEL, "none", 600),
        [
            {"role": "system", "content": "Talk basketball."},
            {"role": "user", "content": "Your take?"},
            {"role": "assistant", "content": "Defense matters."},
            {"role": "user", "content": "What about the record?"},
        ],
        [json.loads(json.dumps(LOOKUP_TOOL))] if tools else None,
    )


def test_guarded_loopback_uses_the_same_usage_request_as_openrouter():
    from app.conversation.provider import ProviderConfig, request_body

    bound = _bound()
    config = ProviderConfig("http://127.0.0.1:8192/v1", "local", "local-fake", None, 600)
    body = request_body(config, _request()["messages"], None)
    bound.prepare(body)
    assert bound.validate_request(json.dumps(body).encode(), model=config.model) == 600


def test_non_byok_null_upstream_breakdown_keeps_the_full_token_charge(tmp_path):
    ledger = _ledger(tmp_path / "budget.jsonl")
    ledger.claim()
    assert ledger.settle(
        _admit(ledger),
        {
            "prompt_tokens": 1000,
            "completion_tokens": 50,
            "cost": 0.000074,
            "is_byok": False,
            "cost_details": {"upstream_inference_cost": None},
        },
    )
    assert ledger.snapshot().upper_cost_nano_usd == 74_000


@pytest.mark.parametrize("tools", [False, True])
def test_product_stream_and_lookup_continuation_are_approved(tools):
    bound = _bound()
    body = _stream_request(tools=tools)
    bound.prepare(body)
    assert bound.validate_request(json.dumps(body).encode(), model=PROVIDER_MODEL) == 600
    body["messages"].extend(
        [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "lookup", "arguments": '{"question":"Record?"}'},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": '{"status":"ok"}'},
            {"role": "system", "content": "Use checked facts."},
        ]
    )
    assert bound.validate_request(json.dumps(body).encode(), model=PROVIDER_MODEL) == 600


@pytest.mark.parametrize(
    "mutation",
    [
        lambda b: b.update(stream=False),
        lambda b: b.update(temperature=0),
        lambda b: b.update(stream_options={"include_usage": False}),
        lambda b: b.update(usage={"include": False}),
        lambda b: b.update(response_format={"type": "json_object"}),
        lambda b: b.update(plugins=[{"id": "web"}]),
        lambda b: b.update(tool_choice="required"),
        lambda b: b.update(parallel_tool_calls=False),
        lambda b: b["tools"][0]["function"].update(name="web_search"),
        lambda b: b["tools"][0]["function"]["parameters"].update(additionalProperties=True),
        lambda b: b["tools"].append({"type": "web_search"}),
        lambda b: b["messages"][1].update(
            content=[{"type": "image_url", "image_url": {"url": "https://example.com"}}]
        ),
        lambda b: b["messages"][1].update(name="extra"),
        lambda b: b["provider"].update(only=["morph/fp8"]),
        lambda b: b["provider"].update(allow_fallbacks=True),
        lambda b: b["provider"].update(allow_fallbacks=0),
        lambda b: b.update(provider=[]),
        lambda b: b["tools"][0]["function"]["parameters"].update(additionalProperties=0),
        lambda b: b["messages"][1].update(role=[]),
        lambda b: b["provider"]["max_price"].update(request=0.01),
        lambda b: b["reasoning"].update(effort="low"),
    ],
)
def test_mutated_product_stream_is_refused(mutation):
    bound = _bound()
    body = _stream_request(tools=True)
    bound.prepare(body)
    mutation(body)
    with pytest.raises(SpendError):
        bound.validate_request(json.dumps(body).encode(), model=PROVIDER_MODEL)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda b: b["messages"][-2]["tool_calls"][0]["function"].update(name="web_search"),
        lambda b: b["messages"][-1].update(tool_call_id="unknown"),
        lambda b: b["messages"][-2]["tool_calls"][0].update(url="https://example.com"),
        lambda b: b["messages"].pop(),
    ],
)
def test_lookup_continuation_mutations_are_refused(mutation):
    bound = _bound()
    body = _stream_request()
    body["messages"].extend(
        [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "lookup", "arguments": '{"question":"Record?"}'},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": '{"status":"ok"}'},
        ]
    )
    bound.prepare(body)
    mutation(body)
    with pytest.raises(SpendError):
        bound.validate_request(json.dumps(body).encode(), model=PROVIDER_MODEL)


@pytest.mark.parametrize("cost", [0.000976, 0.0009])
def test_priced_usage_with_supported_details_settles_at_token_upper_bound(tmp_path, cost):
    ledger = _ledger(tmp_path / "budget.jsonl")
    ledger.claim()
    seq = _admit(ledger)
    assert (
        ledger.settle(
            seq,
            {
                "prompt_tokens": 8000,
                "completion_tokens": 1200,
                "total_tokens": 9200,
                "cost": cost,
                "is_byok": False,
                "prompt_tokens_details": {"cached_tokens": 100, "audio_tokens": 0},
                "completion_tokens_details": {"reasoning_tokens": 0},
                "cost_details": {"upstream_inference_cost": cost},
            },
        )
        is True
    )
    assert ledger.snapshot().upper_cost_nano_usd == 976_000


def test_prepared_wire_pins_prices_provider_set_and_reasoning():
    bound = _bound()
    body = _request()
    bound.prepare(body)
    assert bound.validate_request(json.dumps(body).encode(), model=PROVIDER_MODEL) == 1200
    assert body["provider"]["max_price"] == {"prompt": 0.05, "completion": 0.48, "request": 0}
    assert body["provider"]["allow_fallbacks"] is False
    assert body["reasoning"]["effort"] == "none"


@pytest.mark.parametrize(
    "mutation",
    [
        lambda body: body.update(max_tokens=1201),
        lambda body: body.update(plugins=[{"id": "web"}]),
        lambda body: body.update(models=["another-model"]),
        lambda body: body["reasoning"].update(effort="high"),
        lambda body: body["provider"]["max_price"].update(prompt=0.051),
        lambda body: body["provider"].update(only=["unapproved"]),
        lambda body: body["provider"].update(allow_fallbacks=True),
    ],
)
def test_cost_bypasses_are_refused_before_the_wire(mutation):
    bound = _bound()
    body = _request()
    bound.prepare(body)
    mutation(body)
    with pytest.raises(SpendError):
        bound.validate_request(json.dumps(body).encode(), model=PROVIDER_MODEL)
