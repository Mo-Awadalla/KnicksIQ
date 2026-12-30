"""Recompute warm chat metrics from matched stream and server observations."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

SCHEMA = "chat-load-v1"
CONCURRENCY = 10
PATHS = ("archive", "analyst")
# Both paths plan and write with the model, so one limit covers them.
REPLY_LIMIT_MS = 6000


def _p95(values: list[float]) -> float | None:
    if not values:
        return None
    return sorted(values)[math.ceil(len(values) * 0.95) - 1]


def matches_path(sample: dict[str, Any]) -> bool:
    calls, route = sample["calls"], sample["route"]
    # A checked reply takes at least one call to plan it and one to write it.
    if type(calls) is not int or calls < 2:
        return False
    if sample["path"] == "archive":
        return route == "found" and sample["evidence_available"] is True
    return route in {"none", "found"}


def metrics(samples: list[dict[str, Any]]) -> dict[str, Any]:
    """Failures stay in their path's denominator, including a missing first delta."""
    if len(samples) != CONCURRENCY * len(PATHS):
        raise ValueError("Expected two waves of ten requests")
    if len({s["id"] for s in samples}) != len(samples):
        raise ValueError("Duplicate request")
    result: dict[str, Any] = {"concurrency": CONCURRENCY, "requests": len(samples)}
    failed = 0
    for path in PATHS:
        batch = [s for s in samples if s["path"] == path]
        if len(batch) != CONCURRENCY or {s["session"] for s in batch} != set(range(CONCURRENCY)):
            raise ValueError("Missing request or conversation")
        first, finish = [], []
        for sample in batch:
            if sample.get("error"):
                continue
            start, end = sample["first_ms"], sample["settled_ms"]
            if (
                not all(type(t) in (int, float) and math.isfinite(t) for t in (start, end))
                or not 0 < start <= end
                or not matches_path(sample)
            ):
                raise ValueError("Unverified answer path or timing")
            first.append(start)
            finish.append(end)
        errors = len(batch) - len(finish)
        failed += errors
        result[f"{path}_requests"] = len(batch)
        result[f"{path}_error_rate"] = errors / len(batch)
        result[f"{path}_first_p95_ms"] = _p95(first)
        result[f"{path}_p95_ms"] = _p95(finish)
    result["error_rate"] = failed / len(samples)
    return result


def passes(measured: dict[str, Any]) -> bool:
    return (
        measured["error_rate"] < 0.01
        and measured["archive_error_rate"] < 0.01
        and measured["analyst_error_rate"] < 0.01
        and all(measured[f"{path}_p95_ms"] <= REPLY_LIMIT_MS for path in PATHS)
    )


def verified(path: Path, item: dict[str, Any], record: dict[str, Any]) -> bool:
    try:
        report = json.loads(path.read_bytes())
        return (
            report["schema"] == SCHEMA
            and report["mode"] == "provider"
            and report["candidate"]
            == {
                "commit": record["tested_commit"],
                "source_sha256": record["candidate"]["source_sha256"],
                "dirty": False,
            }
            and report["data_version"] == record["evaluation_archive"]["data_version"]
            and report["passed"] is True
            and item["metrics"] == report["metrics"] == metrics(report["samples"])
            and passes(report["metrics"])
        )
    except (OSError, KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return False
