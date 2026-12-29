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


async def rehearse_recovery(runtime) -> dict:
    """Exercise retry and replay through real HTTP with a local scripted provider."""
    from app.tests.support.chat_client import current, message, plan, state, text_call, token

    outage = {"stage": "planner", "status": 503}
    await plan(runtime, [outage, text_call("The bench gives them a real chance.")])
    headers, command = token(), message("What do you think of our bench?")
    async with httpx.AsyncClient(
        base_url=runtime.base_url, timeout=20, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        interrupted, _ = await stream_turn(client, command, headers["X-Chat-Token"])
        before_retry = await state(runtime)
        retry = {
            "kind": "retry",
            "request_id": str(uuid.uuid4()),
            "expected_revision": interrupted["revision"],
            "exchange_id": command["request_id"],
        }
        completed, _ = await stream_turn(client, retry, headers["X-Chat-Token"])
        after_retry = await state(runtime)
        replay, replay_events = await stream_turn(client, retry, headers["X-Chat-Token"])
        snapshot = await current(client, headers)
        after_replay = await state(runtime)

    def calls(seen: dict) -> tuple[int, int]:
        return len(seen["plan_requests"]), len(seen["requests"])

    checks = {
        "outage_interrupted": interrupted["status"] == "interrupted"
        and interrupted["reason"] == "unavailable"
        and interrupted["text"] == "",
        "outage_called_provider_once": calls(before_retry) == (1, 0),
        "fresh_retry_identity": retry["request_id"] != command["request_id"],
        "retry_completed": completed["status"] == "complete"
        and completed["text"] == "The bench gives them a real chance.",
        "one_exchange": len(snapshot["exchanges"]) == 1
        and snapshot["exchanges"][0]["id"] == command["request_id"]
        and snapshot["exchanges"][0]["reply"]["id"] == retry["request_id"],
        "recovery_planned_and_wrote_once": calls(after_retry) == (2, 1),
        "replay_did_not_regenerate": calls(after_replay) == (2, 1)
        and [name for name, _ in replay_events] == ["settled"],
        "persisted_reply_matches": completed["snapshot"] == replay["snapshot"] == snapshot,
    }
    return {
        "schema": "provider-recovery-rehearsal-v1",
        "evidence_kind": "provider-free-protocol-only",
        "paid_model_quality_verified": False,
        "checks": checks,
        "passed": all(checks.values()),
        "command": command,
        "retry": retry,
        "interrupted": interrupted,
        "completed": completed,
        "replay": replay,
        "provider_calls": sum(calls(after_replay)),
    }


async def recovery_report() -> dict:
    from app.tests.support.conversation_runtime import ConversationRuntime

    with tempfile.TemporaryDirectory(prefix="provider-recovery-") as directory:
        runtime = ConversationRuntime(Path(directory))
        await runtime.start()
        try:
            return await rehearse_recovery(runtime)
        finally:
            await runtime.stop()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-url", help="Disposable loopback PostgreSQL restore")
    parser.add_argument("--redis-port", type=int, help="Disposable loopback Redis")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--rehearse-recovery",
        action="store_true",
        help="Run the provider-free retry rehearsal instead of the 120-case outage evidence",
    )
    args = parser.parse_args()
    if args.rehearse_recovery:
        report = asyncio.run(recovery_report())
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        return int(not report["passed"])
    if args.db_url is None or args.redis_port is None:
        parser.error("--db-url and --redis-port are required for the 120-case outage evidence")
    from eval_process import bind_listener, clean_env, stop_process, validate_db_url, wait_ready
    from eval_runner import DISABLED_ENTRYPOINT, QUESTIONS, REPO, _start_candidate

    db_url = validate_db_url(args.db_url)
    if not 1 <= args.redis_port <= 65535:
        parser.error("--redis-port must be a valid port")
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=REPO).strip():
        parser.error("outage evidence requires a clean candidate checkout")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip()
    rows, question_digest = load_questions(QUESTIONS)
    env = clean_env(db_url)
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
