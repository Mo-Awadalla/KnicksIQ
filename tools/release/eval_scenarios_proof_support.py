"""Shared plumbing for the candidate-proof scenarios.

One loopback stand-in for a bound candidate that preflights and signs exactly as
the real proof surface does, one ASGI driver for the real wrapper, and one
proven fixture: an approval, one admitted upstream attempt on a loopback fake
wire, a signed collection and a sealed ledger. Nothing here talks to a provider,
PostgreSQL, Redis or Qdrant.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from eval_scenario_fixtures import write_dataset
from eval_scenarios_budget_support import (
    PREAMBLE,
    approval_for,
    driver,
    issue,
    proof_key_for,
    sealed,
    wire,
)
from eval_scenarios_service_support import (
    candidate,
    service_collect,
    service_score,
    synthetic_identity,
)


def call_asgi(
    app: Any, *, path: str, body: dict[str, Any], headers: list[tuple[bytes, bytes]] | None = None
) -> tuple[int, dict[str, str], dict[str, Any]]:
    """Drive one ASGI request through the real wrapper: status, headers and parsed body."""
    import asyncio

    sent: list[dict[str, Any]] = []
    incoming = [{"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}]

    async def receive() -> dict[str, Any]:
        return incoming.pop(0) if incoming else {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "headers": list(headers or []),
        "query_string": b"",
        "http_version": "1.1",
        "scheme": "http",
        "server": ("127.0.0.1", 0),
        "client": ("127.0.0.1", 1),
    }
    asyncio.run(app(scope, receive, send))
    start = sent[0]
    response_headers = {
        key.decode("latin-1").lower(): value.decode("latin-1") for key, value in start["headers"]
    }
    payload = b"".join(
        message["body"] for message in sent if message["type"] == "http.response.body"
    )
    return int(start["status"]), response_headers, json.loads(payload or b"{}")


def proven_run(directory: Path) -> dict[str, Any]:
    """Approve, admit one upstream attempt on a fake wire, collect signed, then seal."""
    questions, expectations = write_dataset(directory)
    identity, labels, mapping = synthetic_identity(directory, questions, expectations)
    responses = directory / "responses.jsonl"
    with wire() as (upstream, _):
        _, binding = approval_for(
            directory, base_url=upstream, cap=8, identity=identity, labels=labels
        )
        config, announced = issue(directory, binding, "run")
        spent = driver(
            directory,
            "spend",
            PREAMBLE
            + f"""
bind_run_guard()
adapter({binding.provider_base_url!r}, {binding.provider_model!r})._generate_sync("s", "u")
print(json.dumps({{"ok": True}}))
""",
            env={"EVAL_RUN_CONFIG": str(config), "EVAL_RUN_CONFIG_SHA256": announced},
        )
    key = proof_key_for(binding)
    with candidate(binding, key=key) as (base_url, _):
        collected = service_collect(
            directory, base_url, questions, expectations, responses, config, announced
        )
    sealed(binding)
    return {
        "binding": binding,
        "key": key,
        "config": config,
        "announced": announced,
        "questions": questions,
        "expectations": expectations,
        "mapping": mapping,
        "responses": responses,
        "spent": spent,
        "collected": collected,
    }


def score_service(run: dict[str, Any], responses: Path, output: Path):
    return service_score(
        run["questions"],
        run["expectations"],
        run["mapping"],
        responses,
        run["config"],
        run["announced"],
        output,
    )


def rows_of(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def write_rows(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.write_text(
        "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows), encoding="utf-8"
    )
    return path
