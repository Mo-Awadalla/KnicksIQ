"""Service-profile fixtures: the loopback candidate, the identity helper and the CLI caller.

These are the pieces every service scenario shares, not scenarios themselves. The
candidate stand-in signs like the real bound entrypoint, so a service collection
can be driven end to end without a provider, Redis, Qdrant or PostgreSQL.
"""

from __future__ import annotations

import json
import subprocess
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from app.evaluation.candidate_proof import (  # noqa: E402
    CHALLENGE_HEADER,
    PREFLIGHT_PATH,
    PROOF_HEADER,
    ProofSigner,
    RunProofKey,
    canonical_digest,
    encode_header,
    preflight_body,
)
from app.evaluation.labels import (  # noqa: E402
    evaluation_identity,
    identity_digest,
    load_labels,
)
from app.evaluation.mapping import load_mapping  # noqa: E402
from app.evaluation.provider_guard import RunBinding  # noqa: E402
from eval_scenario_fixtures import dump, synthetic_mapping
from eval_scenario_support import run_cli
from eval_scenarios_budget_support import proof_key_for


class StageCandidate(BaseHTTPRequestHandler):
    signer: ProofSigner | None = None
    refuse_preflight = False
    on_turn: Callable[[int], None] | None = None

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path.rstrip("/") == PREFLIGHT_PATH:
            self._preflight(body)
            return
        self.server.requests.append(body)  # type: ignore[attr-defined]
        if self.on_turn:
            self.on_turn(len(self.server.requests))  # type: ignore[attr-defined]
        from app.evaluation.chat_stream import response_from_events

        request_id = body["request_id"]
        revision = body["expected_revision"] + 2
        snapshot = {
            "revision": revision,
            "exchanges": [
                {
                    "id": request_id,
                    "message": body["message"],
                    "reply": {"id": request_id, "text": "Synthetic.", "status": "complete"},
                }
            ],
        }
        events = [
            (
                "accepted",
                {"request_id": request_id, "exchange_id": request_id, "revision": revision - 1},
            ),
            ("delta", {"request_id": request_id, "text": "Synthetic."}),
            ("settled", {"request_id": request_id, "snapshot": snapshot}),
        ]
        if self.signer is not None:
            proof = self.signer.sign(
                kind="response",
                nonce=str(self.headers.get(CHALLENGE_HEADER) or ""),
                request_sha256=canonical_digest(body),
                http_status=200,
                response_sha256=canonical_digest(response_from_events(events)),
            )
            events.append(("evaluation_proof", proof.as_dict()))
        encoded = "".join(
            f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _preflight(self, challenge: dict[str, Any]) -> None:
        signer = self.signer
        if signer is None or self.refuse_preflight:
            self._reply(404, {"error": {"code": "no_preflight"}}, None)
            return
        nonce = str(challenge.get("nonce") or "")
        payload = preflight_body(
            nonce=nonce,
            run_id=signer.run_id,
            config_sha256=signer.config_sha256,
            scope=signer.scope,
            proof_scope=signer.proof_scope,
            public_key=signer.public_key,
        )
        proof = signer.sign(
            kind="preflight",
            nonce=nonce,
            request_sha256=canonical_digest(challenge),
            http_status=200,
            response_sha256=canonical_digest(payload),
        )
        self._reply(200, payload, proof)

    def _reply(self, status: int, payload: dict[str, Any], proof: Any) -> None:
        encoded = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        if proof is not None:
            self.send_header(PROOF_HEADER, encode_header(proof.as_dict()))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format: str, *args: Any) -> None:
        return


def signer_of(binding: RunBinding, key: RunProofKey) -> ProofSigner:
    return ProofSigner(
        key,
        run_id=binding.run_id,
        approval_sha256=binding.approval_sha256,
        config_sha256=binding.config_sha256,
        scope=binding.scope,
    )


@contextmanager
def candidate(
    binding: RunBinding | None = None,
    *,
    on_turn: Callable[[int], None] | None = None,
    key: RunProofKey | None = None,
    refuse_preflight: bool = False,
) -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """Serve a stand-in candidate; bound to a run, it signs like the real entrypoint."""
    signer = signer_of(binding, key or proof_key_for(binding)) if binding is not None else None
    handler = type(
        "StageCandidateForRun",
        (StageCandidate,),
        {
            "signer": signer,
            "on_turn": staticmethod(on_turn) if on_turn else None,
            "refuse_preflight": refuse_preflight,
        },
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.requests = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", server.requests  # type: ignore[attr-defined]
    finally:
        server.shutdown()
        server.server_close()


def synthetic_identity(
    directory: Path, questions: Path, expectations: Path
) -> tuple[str, str, Path]:
    """The identity an approval for this synthetic dataset must bind, and its mapping file."""
    mapping_path = dump(directory / "runtime-mapping.json", synthetic_mapping())
    labels = load_labels(questions, expectations)
    mapping = load_mapping(mapping_path)
    identity = identity_digest(
        evaluation_identity(labels, mapping_sha256=mapping.file_sha256, documents_sha256=None)
    )
    return identity, labels.labels_sha256, mapping_path


def service_collect(
    directory: Path,
    base_url: str,
    questions: Path,
    expectations: Path,
    responses: Path,
    config: Path,
    announced: str,
    *extra: str,
) -> subprocess.CompletedProcess[str]:
    return run_cli(
        [
            "collect",
            "--questions",
            str(questions),
            "--expectations",
            str(expectations),
            "--base-url",
            base_url,
            "--profile",
            "service",
            "--responses",
            str(responses),
            "--run-config",
            str(config),
            "--run-config-sha256",
            announced,
            *extra,
        ],
        cwd=directory,
    )


def service_score(
    questions: Path,
    expectations: Path,
    mapping: Path,
    responses: Path,
    config: Path,
    announced: str,
    output: Path,
) -> subprocess.CompletedProcess[str]:
    return run_cli(
        [
            "score",
            "--questions",
            str(questions),
            "--expectations",
            str(expectations),
            "--mapping",
            str(mapping),
            "--responses",
            str(responses),
            "--profile",
            "service",
            "--run-config",
            str(config),
            "--run-config-sha256",
            announced,
            "--output",
            str(output),
        ],
        cwd=output.parent,
    )


__all__ = [
    "StageCandidate",
    "candidate",
    "service_collect",
    "service_score",
    "signer_of",
    "synthetic_identity",
]
