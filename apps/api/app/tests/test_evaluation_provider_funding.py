"""Unfunded or malformed provider accounting must not start a paid evaluation.

Failure modes are debt, an exactly empty balance, booleans mistaken for money,
missing amounts, negative counters, nonfinite amounts and wrong JSON types.
"""

import io
import json
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.evaluation import provider_funding
from app.evaluation.provider_funding import FundingError, positive_credit_balance
from app.evaluation.spend_bound import PROVIDER_MODEL


def test_available_credit_is_computed_without_binary_float_rounding():
    available = positive_credit_balance({"data": {"total_credits": 10, "total_usage": 4.75}})
    assert available == Decimal("5.25")


@pytest.mark.parametrize(
    "payload",
    [
        {"data": {"total_credits": 35, "total_usage": 35.204531272}},
        {"data": {"total_credits": 10, "total_usage": 10}},
        {"data": {"total_credits": 0, "total_usage": 0}},
        {"data": {"total_credits": True, "total_usage": 0}},
        {"data": {"total_credits": 10, "total_usage": False}},
        {"data": {"total_credits": "10", "total_usage": 0}},
        {"data": {"total_credits": -1, "total_usage": 0}},
        {"data": {"total_credits": 10, "total_usage": -1}},
        {"data": {"total_credits": float("inf"), "total_usage": 0}},
        {"data": {"total_credits": 10, "total_usage": float("nan")}},
        {"data": {"total_credits": 10}},
        {"data": None},
        {},
    ],
)
def test_unfunded_or_unverifiable_accounting_cannot_authorize_a_run(payload):
    with pytest.raises(FundingError):
        positive_credit_balance(payload)


@pytest.fixture
def listing(monkeypatch):
    route = {
        "tag": "wafer/us",
        "model_id": PROVIDER_MODEL,
        "context_length": 1_048_576,
        "pricing": {
            "prompt": "0.00000005",
            "completion": "0.00000048",
            "input_cache_read": "0.000000018",
            "discount": 0,
        },
        "supported_parameters": ["temperature", "max_tokens", "tools", "tool_choice", "reasoning"],
        "supports_tool_choice": {"auto": True},
    }
    endpoints = [route]

    def fetch(req, **kwargs):
        assert not req.has_header("Authorization")
        return io.BytesIO(
            json.dumps({"data": {"id": PROVIDER_MODEL, "endpoints": endpoints}}).encode()
        )

    monkeypatch.setattr(provider_funding, "_guarded_opener", lambda: SimpleNamespace(open=fetch))
    return endpoints


def test_only_billing_and_route_terms_bind_the_price_quote(listing):
    quote = provider_funding.live_spend_bound(2_000_000_000)
    assert quote.reservation_nano_usd == 53_004_800
    listing[0]["uptime_last_30m"] = 90
    listing.append({"tag": "other", "pricing": {}})
    assert provider_funding.live_spend_bound(2_000_000_000) == quote
    listing[0]["pricing"]["input_cache_read"] = "0.000000019"
    assert provider_funding.live_spend_bound(2_000_000_000) != quote


@pytest.mark.parametrize(
    "change",
    [
        lambda routes: routes.clear(),
        lambda routes: routes.append(dict(routes[0])),
        lambda routes: routes[0].update(context_length=2_097_152),
        lambda routes: routes[0].update(model_id="another/model"),
        lambda routes: routes[0].update(supported_parameters=["temperature"]),
        lambda routes: routes[0].update(supports_tool_choice={"auto": False}),
        lambda routes: routes[0]["pricing"].update(prompt="0.000000051"),
        lambda routes: routes[0]["pricing"].update(completion="0.0000005"),
        lambda routes: routes[0]["pricing"].update(request="0.01"),
        lambda routes: routes[0]["pricing"].update(input_cache_read="0.001"),
        lambda routes: routes[0]["pricing"].update(input_cache_read="NaN"),
        lambda routes: routes[0]["pricing"].update(extra_charge="1"),
        lambda routes: routes[0].update(pricing=None),
    ],
)
def test_ineligible_endpoint_cannot_supply_an_evaluation_quote(listing, change):
    change(listing)
    with pytest.raises(FundingError):
        provider_funding.live_spend_bound(2_000_000_000)
