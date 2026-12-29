"""Exercise ten real conversations on a private loopback candidate.

Use --authorized only after approval for provider traffic. --rehearsal is for an
isolated fixture with a scripted upstream and relaxed local rate limits; never
point it at a billed service. Neither flag changes the server configuration.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from app.evaluation import chat_load
from app.evaluation.candidate_identity import candidate_identity
from app.evaluation.chat_stream import stream_turn
from app.evaluation.collection_transport import validate_base_url

# Each second wave continues the first in the same tab. Don't use the acceptance panel.
QUESTIONS = (
    ("What was the Knicks record this season?", "Are we contenders this season?"),
    ("What was Brunson's scoring average this season?", "Do you trust him as the closer?"),
    ("How many assists did Brunson average this season?", "Would you give him more help?"),
    ("How many points did Towns average this season?", "Is he worth building around?"),
    ("How many rebounds did Towns average this season?", "What do you make of his defense?"),
    ("How many games did the Knicks play this season?", "How do you feel about this team?"),
    ("How many total points did the Knicks score this season?", "Do you buy our offense?"),
    ("How many games did we win this season?", "Would you stick with this rotation?"),
    ("How many total assists did Brunson have this season?", "Is he doing too much?"),
    ("How many points per game did the Knicks score this season?", "Sell me on this team."),
)


async def _measure(
    client: httpx.AsyncClient, session: int, token: str, wave: int
) -> dict[str, Any]:
    command = {
        "kind": "message",
        "message": QUESTIONS[session][wave],
        "request_id": str(uuid.uuid4()),
        "expected_revision": 2 * wave,
    }
    sample: dict[str, Any] = {
        "id": command["request_id"],
        "session": session,
        "path": chat_load.PATHS[wave],
    }
    started = time.perf_counter()

    def observe(name: str, data: dict[str, Any]) -> None:
        if name == "delta" and "first_ms" not in sample and str(data.get("text", "")).strip():
            sample["first_ms"] = (time.perf_counter() - started) * 1000
        elif name == "settled":
            sample["settled_ms"] = (time.perf_counter() - started) * 1000

    try:
        body, _ = await stream_turn(client, command, token, on_event=observe)
        exchanges = body["snapshot"]["exchanges"]
        if body["status"] != "complete" or "first_ms" not in sample:
            sample["error"] = body.get("reason") or "no_content"
        elif tuple(e["message"] for e in exchanges) != QUESTIONS[session][: wave + 1]:
            sample["error"] = "wrong_history"
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        sample["error"] = type(exc).__name__
    return sample


def _match_log(samples: list[dict[str, Any]], path: Path, offset: int) -> None:
    # Inspect only this run's command IDs. Never copy text, tokens or raw log lines.
    pending = {s["id"]: s for s in samples}
    with path.open("rb") as log:
        log.seek(offset)
        for line in log:
            if not line.startswith(b"{"):
                continue
            event = json.loads(line)
            if event.get("event") != "conversation.turn":
                continue
            sample = pending.pop(event.get("command_id"), None)
            if not sample:
                continue
            sample.update(
                calls=event["calls"],
                route=event["route"],
                evidence_available=event["evidence_available"],
            )
            if "error" not in sample and (
                event["outcome"] != "complete" or not chat_load.matches_path(sample)
            ):
                sample["error"] = "unexpected_route"
    for sample in pending.values():
        sample.setdefault("error", "missing_turn_log")


async def run(args: argparse.Namespace) -> dict:
    base = validate_base_url(args.base_url)
    candidate = candidate_identity()
    if not args.rehearsal and candidate["dirty"]:
        raise ValueError("Provider load requires a clean checkout")
    headers = {"X-Forwarded-Proto": "https"} if args.local_https_proxy else {}
    tokens = [secrets.token_urlsafe(32) for _ in QUESTIONS]
    samples: list[dict[str, Any]] = []
    async with httpx.AsyncClient(
        base_url=base, headers=headers, timeout=60, trust_env=False
    ) as client:

        async def ready() -> None:
            status = (await client.get("/health/ready")).raise_for_status().json()
            if status["status"] != "ready" or status["data_version"] != args.data_version:
                raise ValueError("The candidate archive changed or is unavailable")

        start = time.perf_counter()
        await ready()
        readiness_ms = (time.perf_counter() - start) * 1000
        initial = await _measure(client, 0, secrets.token_urlsafe(32), 0)
        if initial.get("error"):
            raise ValueError("Initial archive request did not complete")
        offset = args.turn_log.stat().st_size
        for wave in range(len(chat_load.PATHS)):
            if not args.rehearsal:
                # Production allows ten turns per rolling minute from one address.
                await asyncio.sleep(61)
            await ready()
            samples.extend(
                await asyncio.gather(
                    *(_measure(client, i, token, wave) for i, token in enumerate(tokens))
                )
            )
        await ready()
    _match_log(samples, args.turn_log, offset)
    if candidate != candidate_identity():
        raise ValueError("Source changed during the workload")
    measured = chat_load.metrics(samples)
    return {
        "schema": chat_load.SCHEMA,
        "mode": "rehearsal" if args.rehearsal else "provider",
        "observed_at": datetime.now(UTC).isoformat(),
        "candidate": candidate,
        "data_version": args.data_version,
        "initial_readiness_ms": readiness_ms,
        "initial_archive_ms": initial["settled_ms"],
        "metrics": measured,
        "samples": samples,
        "passed": chat_load.passes(measured),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--data-version", required=True)
    parser.add_argument("--turn-log", type=Path, required=True, help="Candidate's JSON stdout log")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--local-https-proxy", action="store_true")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--authorized", action="store_true")
    mode.add_argument("--rehearsal", action="store_true")
    args = parser.parse_args()
    result = asyncio.run(run(args))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result["metrics"], indent=2))
    raise SystemExit(0 if result["passed"] else 1)


if __name__ == "__main__":
    main()
