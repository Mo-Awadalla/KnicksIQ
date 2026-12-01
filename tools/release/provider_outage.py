"""Verify the public chat contract with the provider disabled and local Redis enabled."""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import httpx
from app.evaluation.chat_stream import stream_turn
from app.evaluation.labels import load_questions
from eval_process import bind_listener, clean_env, stop_process, validate_db_url, wait_ready
from eval_runner import DISABLED_ENTRYPOINT, QUESTIONS, REPO, _start_candidate


async def verify_cases(base_url: str, rows: list[dict]) -> dict[str, dict]:
    results = {}
    async with httpx.AsyncClient(base_url=base_url, trust_env=False, timeout=10) as client:
        for row in rows:
            token = secrets.token_urlsafe(32)
            request_id = str(uuid.uuid4())
            command = {
                "kind": "message",
                "message": row["question"],
                "request_id": request_id,
                "expected_revision": 0,
            }
            try:
                reply, events = await stream_turn(client, command, token)
                snapshot = reply["snapshot"]
                interrupted = (
                    reply["request_id"] == request_id
                    and reply["status"] == "interrupted"
                    and reply["reason"] == "unavailable"
                    and reply["text"] == ""
                    and [name for name, _ in events] == ["accepted", "settled"]
                    and len(snapshot["exchanges"]) == 1
                    and snapshot["exchanges"][0]["message"] == row["question"]
                )
                current = await client.get("/chat/current", headers={"X-Chat-Token": token})
                current.raise_for_status()
                replay, replay_events = await stream_turn(client, command, token)
                recovered = current.json() == snapshot == replay["snapshot"] and [
                    name for name, _ in replay_events
                ] == ["settled"]
                results[row["id"]] = {"interrupted": interrupted, "recovered": recovered}
            except (httpx.HTTPError, ValueError, KeyError, IndexError, StopIteration) as exc:
                results[row["id"]] = {"error": type(exc).__name__}
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-url", required=True, help="Disposable loopback PostgreSQL restore")
    parser.add_argument("--redis-port", type=int, required=True, help="Disposable loopback Redis")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    db_url = validate_db_url(args.db_url)
    if not 1 <= args.redis_port <= 65535:
        parser.error("--redis-port must be a valid port")
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=REPO).strip():
        parser.error("outage evidence requires a clean candidate checkout")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip()
    rows, question_digest = load_questions(QUESTIONS)
    env = clean_env(db_url, loop_enabled=False)
    env["REDIS_URL"] = f"redis://127.0.0.1:{args.redis_port}/0"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(prefix="provider-outage-") as directory,
        bind_listener() as listener,
        args.output.with_suffix(".api.log").open("w", encoding="utf-8") as log,
    ):
        base = f"http://127.0.0.1:{listener.getsockname()[1]}"
        candidate = _start_candidate(
            entrypoint=DISABLED_ENTRYPOINT,
            listener=listener,
            working=Path(directory),
            env=env,
            log=log,
        )
        listener.close()
        try:
            readiness = wait_ready(base, candidate, time.monotonic() + 20)
            cases = asyncio.run(verify_cases(base, rows))
        finally:
            cleanup = stop_process(candidate)
    if cleanup:
        raise RuntimeError("; ".join(cleanup))
    report = {
        "schema": "provider-outage-v1",
        "tested_commit": commit,
        "questions_sha256": question_digest,
        "data_version": readiness["data_version"],
        "cases": cases,
    }
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    passed = sum(item == {"interrupted": True, "recovered": True} for item in cases.values())
    print(f"{passed}/{len(rows)} cases interrupted and recovered; evidence: {args.output}")
    return int(passed != 120 or len(rows) != 120)


if __name__ == "__main__":
    raise SystemExit(main())
