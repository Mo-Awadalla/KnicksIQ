"""Verify funding and the live text-only route before a paid run acquires authority."""

from __future__ import annotations

import ipaddress
import json
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlsplit

from app.evaluation.provider_approval import digest
from app.evaluation.spend_bound import (
    COMPLETION_NANO_USD_PER_TOKEN,
    ELIGIBLE_PROVIDER_TAGS,
    MAX_COMPLETION_TOKENS,
    MODEL_CONTEXT_TOKENS,
    PROMPT_NANO_USD_PER_TOKEN,
    PROVIDER_BASE_URL,
    PROVIDER_MODEL,
    SpendBound,
)
from app.services.report_llm import _guarded_opener


class FundingError(ValueError):
    pass


def positive_credit_balance(payload: Any) -> Decimal:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise FundingError("Provider credit accounting has no usable data")
    amounts = []
    for name in ("total_credits", "total_usage"):
        value = data.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
            raise FundingError("Provider credit accounting has an invalid amount")
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0:
            raise FundingError("Provider credit accounting has an invalid amount")
        amounts.append(amount)
    balance = amounts[0] - amounts[1]
    if balance <= 0:
        raise FundingError("Provider credit balance is not positive; funding is required")
    return balance


def _nano_rate(price: Any) -> Decimal:
    try:
        value = Decimal(str(price))
    except InvalidOperation as exc:
        raise FundingError("Unverifiable provider rate") from exc
    if not value.is_finite() or not 0 <= value <= 1:
        raise FundingError("Unverifiable provider rate")
    return value * 1_000_000_000


def live_spend_bound(max_total_nano_usd: int) -> SpendBound:
    """Pin billing terms, not rolling uptime or the order of unrelated providers."""
    request = urllib.request.Request(f"{PROVIDER_BASE_URL}/models/{PROVIDER_MODEL}/endpoints")
    try:
        with _guarded_opener().open(request, timeout=10) as response:
            data = json.load(response)["data"]
        endpoints = data["endpoints"]
        if data["id"] != PROVIDER_MODEL or not isinstance(endpoints, list):
            raise FundingError("Unexpected model metadata")
        (route,) = (row for row in endpoints if row["tag"] in ELIGIBLE_PROVIDER_TAGS)
        pricing = route["pricing"]
        required = {"tools", "tool_choice", "max_tokens", "temperature", "reasoning"}
        if (
            route["model_id"] != PROVIDER_MODEL
            or route["context_length"] != MODEL_CONTEXT_TOKENS
            or not required.issubset(route["supported_parameters"])
            or route["supports_tool_choice"]["auto"] is not True
            or not isinstance(pricing, dict)
        ):
            raise FundingError("The approved chat route is not available")
        if (
            _nano_rate(pricing["prompt"]) != PROMPT_NANO_USD_PER_TOKEN
            or _nano_rate(pricing["completion"]) != COMPLETION_NANO_USD_PER_TOKEN
            or _nano_rate(pricing.get("input_cache_read", 0)) > PROMPT_NANO_USD_PER_TOKEN
            or any(
                _nano_rate(value) != 0
                for field, value in pricing.items()
                if field not in {"prompt", "completion", "input_cache_read"}
            )
        ):
            raise FundingError("Published prices differ from the approved rate card")
    except FundingError:
        raise
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        raise FundingError("Could not verify the approved OpenRouter endpoint") from exc
    return SpendBound(
        max_total_nano_usd=max_total_nano_usd,
        model_context_tokens=MODEL_CONTEXT_TOKENS,
        max_completion_tokens=MAX_COMPLETION_TOKENS,
        prompt_nano_usd_per_token=PROMPT_NANO_USD_PER_TOKEN,
        completion_nano_usd_per_token=COMPLETION_NANO_USD_PER_TOKEN,
        provider_tags=ELIGIBLE_PROVIDER_TAGS,
        pricing_sha256=digest(pricing),
        endpoints_sha256=digest(
            {
                "model": route["model_id"],
                "tag": route["tag"],
                "context_length": route["context_length"],
                "required_parameters": sorted(required),
            }
        ),
    )


def verify_provider_funding(provider_base_url: str, api_key: str) -> None:
    origin = provider_base_url.strip().rstrip("/")
    if origin != PROVIDER_BASE_URL:
        try:
            parts = urlsplit(origin)
            host = parts.hostname or ""
            local = host == "localhost" or ipaddress.ip_address(host).is_loopback
        except ValueError as exc:
            raise FundingError("Provider funding origin is invalid or not a local fake") from exc
        if local and parts.scheme in {"http", "https"}:
            return
        raise FundingError("Only the approved provider or a local fake may pass funding checks")
    request = urllib.request.Request(
        PROVIDER_BASE_URL + "/credits",
        headers={"Authorization": "Bearer " + api_key},
        method="GET",
    )
    try:
        with _guarded_opener().open(request, timeout=10) as response:
            payload = json.loads(response.read(), parse_float=Decimal)
    except urllib.error.HTTPError as exc:
        raise FundingError(f"Read-only provider funding check failed with HTTP {exc.code}") from exc
    except (OSError, ValueError, RuntimeError) as exc:
        raise FundingError("Read-only provider funding check could not be verified") from exc
    positive_credit_balance(payload)
