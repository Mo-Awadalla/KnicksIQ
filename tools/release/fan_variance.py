"""Collect independent local fan runs and report every reviewed repetition.

Hashes bind local artifacts, not signed proof, provider authorization or release approval.
Reviews remain separate human-authored fan_chat reviews. No best-of selection is performed.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import statistics
import uuid
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.evaluation.conversation_panel import MIN_RUNS, SCHEMA

from tools.release import fan_chat

EVIDENCE = (
    "Local transcript review only. Hashes are not signed proof. "
    "Provider authorization and human/operator approval remain external."
)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def load(path: Path) -> Any:
    return json.loads(path.read_text(), object_pairs_hook=unique_object)


def local_url(value: str) -> str:
    parts = urlsplit(value)
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("Base URL must not contain credentials, query or fragment")
    return fan_chat.validate_base_url(value)


def summary(values: list[int], names: list[str]) -> dict[str, Any]:
    low = min(values)
    return {
        "min": low,
        "mean": statistics.mean(values),
        "max": max(values),
        "sample_variance": statistics.variance(values) if len(values) > 1 else None,
        "worst_runs": [name for name, value in zip(names, values, strict=True) if value == low],
    }


def completion(rows: list[Any]) -> tuple[dict[str, bool], int, int]:
    cases = fan_chat.conversations()
    indexed = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("id") not in cases or row["id"] in indexed:
            raise ValueError("Unknown, malformed or duplicate conversation")
        indexed[row["id"]] = row
    complete, interrupted, missing = {}, 0, 0
    for key, case in cases.items():
        turns = indexed.get(key, {}).get("turns", [])
        if not isinstance(turns, list) or any(not isinstance(t, dict) for t in turns):
            raise ValueError(f"Malformed turns: {key}")
        expected = case["questions"]
        observed = Counter(
            t["question"]
            for t in turns
            if isinstance(t.get("question"), str)
            and isinstance(t.get("text"), str)
            and t["text"].strip()
        )
        missing += sum((Counter(expected) - observed).values())
        interrupted += sum(t.get("status") != "complete" for t in turns)
        complete[key] = (
            len(turns) == len(expected)
            and [turn.get("question") for turn in turns] == expected
            and all(
                t.get("status") == "complete"
                and isinstance(t.get("text"), str)
                and bool(t["text"].strip())
                and not re.search(r"\[\[f\d+\]\]|DSML|<tool_call|<function_call", t["text"])
                for t in turns
            )
        )
    return complete, interrupted, missing


def report(directory: Path, expected_runs: int) -> dict[str, Any]:
    if expected_runs < MIN_RUNS:
        raise ValueError(f"At least {MIN_RUNS} repetitions are required")
    cases = fan_chat.conversations()
    expected_turns = sum(len(case["questions"]) for case in cases.values())
    names = [f"run-{n:03}" for n in range(1, expected_runs + 1)]
    errors = []
    if not directory.is_dir():
        errors.append("Report directory does not exist")
    elif {p.name for p in directory.glob("run-*")} != set(names):
        errors.append("Run directories differ from the expected repetitions")
    runs = []
    identities, batches, nonces, snapshots, turn_ids = set(), set(), set(), set(), set()
    source = digest(fan_chat.CASES)
    for name in names:
        root = directory / name
        run: dict[str, Any] = {
            "run_id": name,
            "errors": [],
            "passed": dict.fromkeys(fan_chat.AUDIENCES, 0),
            "interrupted_turns": 0,
            "missing_turns": expected_turns,
            "complete": dict.fromkeys(cases, False),
            "verdicts": {},
            "meets_fan_bar": False,
        }
        runs.append(run)
        try:
            rows = [
                json.loads(line, object_pairs_hook=unique_object)
                for line in (root / "transcript.jsonl").read_text().splitlines()
            ]
            complete, interrupted, missing = completion(rows)
            run.update(complete=complete, interrupted_turns=interrupted, missing_turns=missing)
            if not all(complete.values()):
                run["errors"].append("Every expected turn must complete with usable text")
            provenance = load(root / "provenance.json")
            if (
                type(provenance["schema_version"]) is not int
                or provenance["schema_version"] != 1
                or provenance["run_id"] != name
                or provenance["suite_sha256"] != source
                or provenance["transcript_sha256"] != digest(root / "transcript.jsonl")
                or provenance["status"] != "complete"
                or type(provenance["planned_runs"]) is not int
                or provenance["planned_runs"] != expected_runs
                or not isinstance(provenance["profile"], str)
                or not provenance["profile"].strip()
            ):
                raise ValueError("Invalid or stale run provenance")
            batch = str(uuid.UUID(provenance["collection_id"]))
            nonce = str(uuid.UUID(provenance["run_nonce"]))
            batches.add(batch)
            if nonce in nonces:
                raise ValueError("Duplicate run nonce")
            nonces.add(nonce)
            local_url(provenance["base_url"])
            run["profile"] = provenance["profile"]
            decisions = load(root / "reviews.json")
            if not isinstance(decisions, dict):
                raise ValueError("Reviews must be an object")
            graded = fan_chat.grade(root / "transcript.jsonl", root / "reviews.json")
            collector = graded["collector"]
            if (
                not isinstance(graded["archive"], str)
                or not graded["archive"].strip()
                or not isinstance(collector, dict)
                or not isinstance(collector.get("commit"), str)
                or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", collector["commit"])
                or not isinstance(collector.get("source_sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", collector["source_sha256"])
                or type(collector.get("dirty")) is not bool
            ):
                raise ValueError("Invalid collector identity or archive version")
            identities.add(
                json.dumps(
                    [graded["archive"], graded["collector"], provenance["profile"]], sort_keys=True
                )
            )
            current_snapshots = {row["snapshot_sha256"] for row in rows}
            current_ids = {str(uuid.UUID(turn["id"])) for row in rows for turn in row["turns"]}
            if (
                str(uuid.UUID(int=0)) in current_ids
                or snapshots & current_snapshots
                or turn_ids & current_ids
                or len(current_snapshots) != len(rows)
                or len(current_ids) != sum(len(row["turns"]) for row in rows)
            ):
                raise ValueError("Repeated saved snapshots or turn identities")
            snapshots.update(current_snapshots)
            turn_ids.update(current_ids)
            run.update(
                passed=graded["passed"],
                fabrications=graded["fabrications"],
                verdicts={key: decision["verdict"] for key, decision in decisions.items()},
                meets_fan_bar=graded["meets_fan_bar"] and not run["errors"],
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            run["errors"].append(f"{type(exc).__name__}: {exc}")
    if len(batches) != 1:
        errors.append("Runs must belong to one collection batch")
    if len(identities) != 1:
        errors.append("Runs must share one collector, archive and declared model profile")
    audiences = {}
    for audience in fan_chat.AUDIENCES:
        scores = [run["passed"][audience] for run in runs]
        audiences[audience] = {
            **summary(scores, names),
            "scores": dict(zip(names, scores, strict=True)),
            "stable": len(set(scores)) == 1,
            "all_runs_pass": all(score >= fan_chat.MIN_PASS for score in scores),
        }
    stability = {}
    for key in cases:
        values = [int(run["complete"][key] and run["verdicts"].get(key) == "pass") for run in runs]
        verdicts = [run["verdicts"].get(key, "unreviewed") for run in runs]
        stability[key] = {
            **summary(values, names),
            "passed_runs": sum(values),
            "complete_runs": sum(run["complete"][key] for run in runs),
            "verdicts": dict(Counter(verdicts)),
            "stable": len(set(verdicts)) == 1 and all(run["complete"][key] for run in runs),
        }
    totals = [sum(run["passed"].values()) for run in runs]
    archive, collector, profile = (
        json.loads(next(iter(identities))) if len(identities) == 1 else (None, None, None)
    )
    return {
        "schema": SCHEMA,
        "evidence": EVIDENCE,
        "suite_sha256": source,
        "archive": archive,
        "collector": collector,
        "profile": profile,
        "expected_runs": expected_runs,
        "expected_turns_per_run": expected_turns,
        "errors": errors,
        "runs": runs,
        "total_passed": summary(totals, names),
        "audiences": audiences,
        "cases": stability,
        "interrupted_turns": sum(run["interrupted_turns"] for run in runs),
        "missing_turns": sum(run["missing_turns"] for run in runs),
        "missing_runs": sum(not (directory / name).is_dir() for name in names),
        "meets_fan_bar": not errors and all(run["meets_fan_bar"] for run in runs),
    }


async def collect(base_url: str, output: Path, runs: int, profile: str) -> dict[str, Any]:
    if runs < MIN_RUNS or not profile.strip():
        raise ValueError("Require at least three repetitions and a declared provider/model profile")
    base_url = local_url(base_url)
    output.mkdir(parents=True, exist_ok=False)
    batch = str(uuid.uuid4())
    source = digest(fan_chat.CASES)
    interrupted = []
    for number in range(1, runs + 1):
        name = f"run-{number:03}"
        root = output / name
        root.mkdir()
        transcript = root / "transcript.jsonl"
        provenance = {
            "schema_version": 1,
            "run_id": name,
            "collection_id": batch,
            "profile": profile,
            "planned_runs": runs,
            "run_nonce": str(uuid.uuid4()),
            "suite_sha256": source,
            "base_url": base_url,
            "status": "interrupted",
            "transcript_sha256": None,
        }
        metadata = root / "provenance.json"
        metadata.write_text(json.dumps(provenance, indent=2) + "\n")
        try:
            await fan_chat.collect(base_url, transcript)
            rows = [json.loads(line) for line in transcript.read_text().splitlines()]
            complete, _, _ = completion(rows)
            provenance["status"] = "complete" if all(complete.values()) else "interrupted"
            if provenance["status"] == "interrupted":
                interrupted.append(name)
        finally:
            if transcript.exists():
                provenance["transcript_sha256"] = digest(transcript)
            metadata.write_text(json.dumps(provenance, indent=2) + "\n")
    return {
        "evidence": EVIDENCE,
        "collection_id": batch,
        "collected_runs": runs,
        "status": "incomplete" if interrupted else "awaiting_separate_reviews",
        "incomplete_runs": interrupted,
        "output": str(output),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--report", type=Path)
    mode.add_argument("--base-url")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--runs", type=int)
    parser.add_argument("--expected-runs", type=int)
    parser.add_argument("--profile", help="Declared provider/model/config label, not a credential")
    parser.add_argument("--authorized", action="store_true")
    args = parser.parse_args()
    try:
        if args.report:
            if args.output or args.runs is not None or args.authorized or args.profile:
                parser.error("Report mode accepts only --report and --expected-runs")
            result = report(args.report, 3 if args.expected_runs is None else args.expected_runs)
            code = int(not result["meets_fan_bar"])
        else:
            if (
                not args.authorized
                or args.output is None
                or args.expected_runs is not None
                or not args.profile
            ):
                parser.error("Collection requires --output, --profile and --authorized")
            result = asyncio.run(
                collect(
                    args.base_url, args.output, 3 if args.runs is None else args.runs, args.profile
                )
            )
            code = int(bool(result["incomplete_runs"]))
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        fan_chat.httpx.HTTPError,
    ) as exc:
        result = {
            "evidence": EVIDENCE,
            "meets_fan_bar": False,
            "errors": [f"{type(exc).__name__}: {exc}"],
        }
        code = 1
    except KeyboardInterrupt:
        result = {
            "evidence": EVIDENCE,
            "meets_fan_bar": False,
            "errors": ["Collection interrupted"],
        }
        code = 1
    print(json.dumps(result, indent=2, allow_nan=False))
    raise SystemExit(code)


if __name__ == "__main__":
    main()
