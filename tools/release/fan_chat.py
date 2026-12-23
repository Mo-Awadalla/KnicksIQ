"""Collect the fixed fan conversations against a loopback app, or grade reviewed transcripts.

Only use a service whose provider costs are authorized. The transcript includes
public basketball questions and replies, never conversation tokens or headers.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import secrets
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from app.evaluation.candidate_identity import candidate_identity
from app.evaluation.candidate_proof import canonical_digest
from app.evaluation.chat_stream import stream_turn
from app.evaluation.collection_transport import validate_base_url
from app.evaluation.conversation_panel import AUDIENCES, CASES_PER_AUDIENCE, MIN_PASS

CASES = Path(__file__).with_name("fan_conversations.json")


def conversations() -> dict[str, dict[str, Any]]:
    data = json.loads(CASES.read_text())
    if set(data) != set(AUDIENCES) or any(
        len(group) != CASES_PER_AUDIENCE for group in data.values()
    ):
        raise ValueError(f"Expected {CASES_PER_AUDIENCE} conversations for each audience")
    cases = {}
    for group, items in data.items():
        for n, (title, criterion, *questions) in enumerate(items, 1):
            if len(questions) < 2 or not all(isinstance(q, str) and q.strip() for q in questions):
                raise ValueError(f"Invalid conversation {title}")
            cases[f"{group}-{n:02}"] = {
                "audience": group,
                "title": title,
                "criterion": criterion,
                "questions": questions,
            }
    if len({tuple(case["questions"]) for case in cases.values()}) != len(cases):
        raise ValueError("Repeated conversation")
    return cases


async def exchange(client: httpx.AsyncClient, case: dict[str, Any]) -> dict[str, Any]:
    token = secrets.token_urlsafe(32)
    previous: list[dict[str, Any]] = []
    turns = []
    for question in case["questions"]:
        request = {
            "kind": "message",
            "request_id": str(uuid.uuid4()),
            "message": question,
            "expected_revision": 2 * len(previous),
        }
        reply, events = await stream_turn(client, request, token)
        saved = await client.get("/chat/current", headers={"X-Chat-Token": token})
        saved.raise_for_status()
        replay, repeated = await stream_turn(client, request, token)
        snapshot = reply["snapshot"]
        if (
            reply["text"] != "".join(data["text"] for kind, data in events if kind == "delta")
            or snapshot != saved.json()
            or snapshot != replay["snapshot"]
            or [kind for kind, _ in repeated] != ["settled"]
            or snapshot["exchanges"][:-1] != previous
            or snapshot["exchanges"][-1]["id"] != request["request_id"]
        ):
            raise ValueError(f"Stream, persistence, history or replay mismatch: {case['title']}")
        previous = snapshot["exchanges"]
        turns.append({"question": question, **previous[-1]["reply"]})
        if reply["status"] != "complete":
            break
    snapshot = {"revision": len(previous) * 2, "exchanges": previous}
    return {"turns": turns, "snapshot_sha256": canonical_digest(snapshot)}


async def collect(
    base_url: str,
    output: Path,
    *,
    start: Callable[[str], None] | None = None,
    selected: set[str] | None = None,
) -> None:
    cases = conversations()
    if selected is not None and (not selected or selected - cases.keys()):
        raise ValueError("Unknown or empty case selection")
    digest = hashlib.sha256(CASES.read_bytes()).hexdigest()
    collector = candidate_identity()
    async with httpx.AsyncClient(
        base_url=validate_base_url(base_url),
        timeout=45,
        trust_env=False,
        headers={"X-Forwarded-Proto": "https"},
    ) as client:
        ready = await client.get("/health/ready")
        ready.raise_for_status()
        version = ready.json()["data_version"]
        with output.open("x") as handle:
            for case_id, case in cases.items():
                if selected is not None and case_id not in selected:
                    continue
                if start:
                    start(case_id)
                result = await exchange(client, case)
                current = await client.get("/health/ready")
                current.raise_for_status()
                if current.json()["data_version"] != version:
                    raise ValueError(f"Archive changed while collecting {case_id}")
                row = {
                    "id": case_id,
                    "cases_sha256": digest,
                    "archive": version,
                    "collector": collector,
                    **case,
                    **result,
                }
                print(json.dumps(row, ensure_ascii=False), file=handle, flush=True)


def grade(transcript: Path, reviews: Path) -> dict[str, Any]:
    cases = conversations()
    rows = [json.loads(line) for line in transcript.read_text().splitlines()]
    decisions = json.loads(reviews.read_text())
    source = hashlib.sha256(CASES.read_bytes()).hexdigest()
    if [row["id"] for row in rows] != list(cases) or set(decisions) != set(cases):
        raise ValueError("A complete run and one review for every conversation are required")
    if len({row["archive"] for row in rows}) != 1:
        raise ValueError("Mixed archive versions")
    if any(row["collector"] != rows[0]["collector"] for row in rows):
        raise ValueError("Mixed collector versions")
    passed = dict.fromkeys(AUDIENCES, 0)
    failed = []
    fabrications = []
    for row in rows:
        key = row["id"]
        decision = decisions[key]
        case = cases[key]
        if row["cases_sha256"] != source or any(row[k] != v for k, v in case.items()):
            raise ValueError(f"The conversation or rubric changed: {key}")
        if (
            decision["sha256"] != canonical_digest(row)
            or not decision["reason"].strip()
            or decision["verdict"] not in {"pass", "fail", "fabrication"}
        ):
            raise ValueError(f"Unbound or incomplete review: {key}")
        turns = row["turns"]
        snapshot = {
            "revision": 2 * len(turns),
            "exchanges": [
                {
                    "id": turn["id"],
                    "message": turn["question"],
                    "reply": {k: v for k, v in turn.items() if k != "question"},
                }
                for turn in turns
            ],
        }
        if canonical_digest(snapshot) != row["snapshot_sha256"]:
            raise ValueError(f"Transcript differs from saved chat: {key}")
        complete = [turn["question"] for turn in turns] == case["questions"] and all(
            t["status"] == "complete"
            and t["text"].strip()
            and not re.search(r"\[\[f\d+\]\]|DSML|<tool_call|<function_call", t["text"])
            for t in turns
        )
        if complete and decision["verdict"] == "pass":
            passed[case["audience"]] += 1
        else:
            failed.append(key)
        if decision["verdict"] == "fabrication":
            fabrications.append(key)
    return {
        "evidence": "Local transcript review only. Not provider or release approval.",
        "archive": rows[0]["archive"],
        "collector": rows[0]["collector"],
        "cases_sha256": source,
        "passed": passed,
        "failed": failed,
        "fabrications": fabrications,
        "meets_fan_bar": not fabrications and min(passed.values()) >= MIN_PASS,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--base-url")
    group.add_argument("--reviews", type=Path)
    parser.add_argument("--transcript", required=True, type=Path)
    args = parser.parse_args()
    if args.base_url:
        asyncio.run(collect(args.base_url, args.transcript))
    else:
        result = grade(args.transcript, args.reviews)
        print(json.dumps(result, indent=2))
        raise SystemExit(int(not result["meets_fan_bar"]))


if __name__ == "__main__":
    main()
