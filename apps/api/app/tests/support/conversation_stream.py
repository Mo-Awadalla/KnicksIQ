"""Loopback-only upstream for real-HTTP conversation proofs.

A turn first asks for a calculation plan, then for the reply, so a script has two queues.
A call marked `"stage": "planner"` answers the next plan request; every other call answers the
next writer request. A plan request with nothing scripted is told no calculation is needed.
Either stage can gate, fragment, corrupt or truncate its stream, or fail with a status.
This fixture never supplies a production fallback or evidence of real-model quality.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

PLANNER = "You turn a Knicks fan's message into a calculation plan"
STAGES = ("planner", "writer")
NO_PLAN: dict[str, Any] = {
    "steps": [
        {"data": {"choices": [{"index": 0, "delta": {"content": '{"none":true}'}}]}},
        {"data": {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}},
        {"data": {"choices": [], "usage": {"cost": 0}}},
        {"data": "[DONE]"},
    ]
}


def stage_of(request: dict[str, Any]) -> str:
    messages = request.get("messages") or [{}]
    return "planner" if str(messages[0].get("content")).startswith(PLANNER) else "writer"


class StreamingUpstream:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.calls: dict[str, list[dict[str, Any]]] = {stage: [] for stage in STAGES}
        self.requests: dict[str, list[dict[str, Any]]] = {stage: [] for stage in STAGES}
        self.gates: dict[str, threading.Event] = {}
        self.active = 0

    def plan(self, calls: list[dict[str, Any]]) -> None:
        with self.lock:
            if self.active:
                raise ValueError("Release active calls before replacing the plan")
            self.calls = {stage: [] for stage in STAGES}
            for call in calls:
                self.calls[call.get("stage", "writer")].append(call)
            self.requests = {stage: [] for stage in STAGES}
            self.gates = {
                step["gate"]: threading.Event()
                for call in calls
                for step in call.get("steps", [])
                if "gate" in step
            }

    def claim(self, request: dict[str, Any]) -> dict[str, Any] | None:
        with self.lock:
            stage = stage_of(request)
            index = len(self.requests[stage])
            self.requests[stage].append(request)
            if index < len(self.calls[stage]):
                call = self.calls[stage][index]
            elif stage == "planner":
                call = NO_PLAN
            else:
                return None
            self.active += 1
            return call

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "requests": list(self.requests["writer"]),
                "plan_requests": list(self.requests["planner"]),
                "active": self.active,
                "gates": {name: gate.is_set() for name, gate in self.gates.items()},
            }

    def handler(self) -> type[BaseHTTPRequestHandler]:
        upstream = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                pass

            def respond(self, status: int, body: object) -> None:
                payload = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                self.wfile.flush()

            def read_body(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 262_144:
                    raise ValueError("Bounded JSON request required")
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError("JSON object required")
                return body

            def do_GET(self) -> None:
                if self.path == "/__control__/state":
                    self.respond(200, upstream.snapshot())
                else:
                    self.respond(404, {"error": "Unknown fixture path"})

            def do_POST(self) -> None:
                try:
                    body = self.read_body()
                    if self.path == "/__control__/plan":
                        calls = body.get("calls")
                        if not isinstance(calls, list) or len(calls) > 32:
                            raise ValueError("A bounded calls list is required")
                        upstream.plan(calls)
                        self.respond(200, {"planned": len(calls)})
                    elif self.path == "/__control__/release":
                        name = body.get("gate")
                        if not isinstance(name, str) or name not in upstream.gates:
                            raise ValueError("Unknown gate")
                        gate = upstream.gates[name]
                        gate.set()
                        self.respond(200, {"released": body["gate"]})
                    elif self.path == "/v1/chat/completions":
                        self.stream(body)
                    else:
                        self.respond(404, {"error": "Unknown fixture path"})
                except (ValueError, KeyError, TypeError) as error:
                    self.respond(400, {"error": str(error)})

            def stream(self, body: dict[str, Any]) -> None:
                call = upstream.claim(body)
                if call is None:
                    self.respond(503, {"error": "Unexpected upstream call"})
                    return
                try:
                    status = call.get("status", 200)
                    if status != 200:
                        self.respond(status, {"error": "Scripted upstream failure"})
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    for step in call.get("steps", []):
                        if "gate" in step:
                            if not upstream.gates[step["gate"]].wait(timeout=45):
                                return
                            continue
                        if "raw" in step:
                            payload = step["raw"].encode()
                        else:
                            data = step["data"]
                            value = (
                                data
                                if isinstance(data, str)
                                else json.dumps(data, ensure_ascii=False)
                            )
                            payload = f"data: {value}\n\n".encode()
                        size = step.get("fragment_bytes", len(payload))
                        if not isinstance(size, int) or size < 1:
                            raise ValueError("Positive fragment size required")
                        for offset in range(0, len(payload), size):
                            fragment = payload[offset : offset + size]
                            self.wfile.write(f"{len(fragment):x}\r\n".encode())
                            self.wfile.write(fragment + b"\r\n")
                            self.wfile.flush()
                    if not call.get("truncate"):
                        self.wfile.write(b"0\r\n\r\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    return
                finally:
                    self.close_connection = True
                    with upstream.lock:
                        upstream.active -= 1

        return Handler


@contextmanager
def serve_upstream(port: int) -> Iterator[int]:
    upstream = StreamingUpstream()
    with ThreadingHTTPServer(("127.0.0.1", port), upstream.handler()) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            for gate in upstream.gates.values():
                gate.set()
            server.shutdown()
            thread.join()
