"""Real loopback HTTP checks for the evaluator's browser-compatible boundary."""

from __future__ import annotations

import copy
import json
import threading
import uuid
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest
from app.evaluation.chat_stream import stream_turn
from app.evaluation.collection_transport import collect_case
from app.evaluation.labels import ExpectationCase
from app.evaluation.observations import canonical_digest, parse_record
from app.evaluation.scoring_chat import score_chat_case
from app.tests.support.chat_client import runtime

__all__ = ["runtime"]


def transcript(request_id):
    return [
        ("accepted", {"request_id": request_id, "exchange_id": request_id, "revision": 1}),
        ("delta", {"request_id": request_id, "text": "A useful reply."}),
        (
            "settled",
            {
                "request_id": request_id,
                "snapshot": {
                    "revision": 2,
                    "exchanges": [
                        {
                            "id": request_id,
                            "message": "Your take?",
                            "reply": {
                                "id": request_id,
                                "text": "A useful reply.",
                                "status": "complete",
                            },
                        }
                    ],
                },
            },
        ),
    ]


@contextmanager
def candidate(fault):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            command = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            events = transcript(command["request_id"])
            content_type = "text/event-stream"
            terminal = events[-1][1]
            reply = terminal["snapshot"]["exchanges"][0]["reply"]
            if fault == "content_type":
                content_type = "application/json"
            elif fault == "replay":
                events = events[-1:]
            elif fault == "revision_regression":
                terminal["snapshot"]["revision"] = 0
            elif fault == "revision_jump":
                terminal["snapshot"]["revision"] = 100
            elif fault == "acceptance_jump":
                events[0][1]["revision"] = 99
                terminal["snapshot"]["revision"] = 100
            elif fault == "replay_jump":
                events = events[-1:]
                terminal["snapshot"]["revision"] = 100
            elif fault == "no_acceptance":
                events.pop(0)
            elif fault == "wrong_exchange":
                events[0][1]["exchange_id"] = str(uuid.uuid4())
            elif fault == "wrong_message":
                terminal["snapshot"]["exchanges"][0]["message"] = "Another fan's question"
            elif fault == "out_of_order":
                events[0], events[1] = events[1], events[0]
            elif fault == "foreign_delta":
                events[1][1]["request_id"] = str(uuid.uuid4())
            elif fault == "mixed_terminal":
                events.append(
                    (
                        "recovery",
                        {
                            "request_id": command["request_id"],
                            "code": "outcome_unknown",
                            "retryable": False,
                        },
                    )
                )
            elif fault == "writing":
                reply["status"] = "writing"
            elif fault == "empty":
                reply["text"] = ""
            elif fault == "false_content":
                reply["text"] = "A different reply."
            elif fault == "missing_reply":
                terminal["snapshot"]["exchanges"] = []
            elif fault == "duplicate_reply":
                terminal["snapshot"]["exchanges"] *= 2
            elif fault == "after_terminal":
                events.append(copy.deepcopy(events[1]))
            elif fault == "missing_terminal":
                events.pop()
            elif fault == "duplicate_field":
                events = [("settled\nevent: settled", terminal)]
            elif fault == "proof_before_terminal":
                events.insert(0, ("evaluation_proof", {}))
            encoded = "".join(
                f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events
            )
            if fault == "unterminated":
                encoded = encoded.rstrip("\n")
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.end_headers()
            self.wfile.write(encoded.encode())

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


FAULTS = [
    "revision_regression",
    "revision_jump",
    "acceptance_jump",
    "replay_jump",
    "content_type",
    "no_acceptance",
    "wrong_exchange",
    "wrong_message",
    "out_of_order",
    "foreign_delta",
    "mixed_terminal",
    "writing",
    "empty",
    "false_content",
    "missing_reply",
    "duplicate_reply",
    "after_terminal",
    "missing_terminal",
    "duplicate_field",
    "proof_before_terminal",
    "unterminated",
]


@pytest.mark.parametrize("fault", FAULTS)
async def test_eval_rejects_streams_the_browser_cannot_complete(fault):
    command = {
        "kind": "message",
        "request_id": str(uuid.uuid4()),
        "expected_revision": 0,
        "message": "Your take?",
    }
    with candidate(fault) as base_url:
        async with httpx.AsyncClient(base_url=base_url, trust_env=False) as client:
            with pytest.raises(ValueError):
                await stream_turn(client, command, "fixture-token")
        record = collect_case(
            base_url,
            ExpectationCase.from_dict(
                {
                    "id": "case",
                    "category": "conversation",
                    "question": "Your take?",
                    "proposed_expectation": {"disposition": "answer"},
                }
            ),
            season="2025-26",
            timeout=2,
        )
    assert record["response"].get("error", {}).get("code") == "transport_failure"


@pytest.mark.parametrize("mode", [None, "replay"])
async def test_eval_accepts_complete_stream(mode):
    command = {
        "kind": "message",
        "request_id": str(uuid.uuid4()),
        "expected_revision": 0,
        "message": "Your take?",
    }
    with candidate(mode) as base_url:
        async with httpx.AsyncClient(base_url=base_url, trust_env=False) as client:
            response, _ = await stream_turn(client, command, "fixture-token")
    assert response["status"] == "complete"
    assert response["text"] == "A useful reply."


@pytest.mark.parametrize("status", [None, "writing", "stopped", "interrupted"])
def test_noncomplete_record_cannot_earn_scored_credit(status):
    request_id = str(uuid.uuid4())
    response = transcript(request_id)[-1][1]
    snapshot = response["snapshot"]
    reply = snapshot["exchanges"][0]["reply"]
    reply["status"] = status
    body = {
        "request_id": request_id,
        "text": reply["text"],
        "status": status,
        "snapshot": snapshot,
        "revision": 2,
        "delta_count": 1,
    }
    record = {
        "case_id": "case",
        "request_id": request_id,
        "http_status": 200,
        "request": {
            "kind": "message",
            "message": "Your take?",
            "request_id": request_id,
            "expected_revision": 0,
        },
        "response": body,
        "response_sha256": canonical_digest(body),
    }
    observation = parse_record(record)
    result = score_chat_case(
        SimpleNamespace(
            id="case", question="Your take?", context=(), disposition="clarify", facts=()
        ),
        observation,
        SimpleNamespace(version="fixture"),
        None,
    )
    assert result.integrity is False
    assert not any(result.checks.values())


async def test_real_completed_turn_remains_eligible_for_scoring(runtime):
    from app.tests.support.chat_client import message, plan, text_call, token

    await plan(runtime, [text_call("A useful reply.")])
    command, headers = message("Your take?"), token()
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        response, _ = await stream_turn(client, command, headers["X-Chat-Token"])
    observation = parse_record(
        {
            "case_id": "case",
            "request_id": command["request_id"],
            "request": command,
            "http_status": 200,
            "response": response,
            "response_sha256": canonical_digest(response),
        }
    )
    assert not observation.problems


async def test_provider_recovery_rehearsal_retries_once(runtime, tmp_path):
    from tools.release.provider_outage import rehearse_recovery

    report = await rehearse_recovery(runtime)
    artifact = tmp_path / "provider-recovery.json"
    artifact.write_text(json.dumps(report, indent=2) + "\n")
    assert report["passed"] is True, artifact.read_text()
