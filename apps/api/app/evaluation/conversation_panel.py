"""Verify the reviewed fan conversation report cited by a release record.

The question set mostly checks deterministic lookups, so this panel is the release check
that exercises the chat model. The bar is recomputed from every run's verdicts; the
report's own pass flag is never enough.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

SCHEMA = "fan-conversation-report-v1"
AUDIENCES = ("casual", "passionate", "statistical", "judgment")
CASES_PER_AUDIENCE = 20
MIN_PASS = 19
MIN_RUNS = 3


def panel_failures(
    report_path: Path,
    suite_path: Path,
    *,
    commit: str | None,
    source_sha256: str | None,
    data_version: str | None,
    model: str | None,
) -> list[str]:
    try:
        report = json.loads(report_path.read_bytes())
        suite = suite_path.read_bytes()
        return _problems(report, suite, commit, source_sha256, data_version, model)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return ["pinned conversation report missing or malformed"]


def _problems(
    report: dict[str, Any],
    suite: bytes,
    commit: str | None,
    source_sha256: str | None,
    data_version: str | None,
    model: str | None,
) -> list[str]:
    problems = []
    if report["schema"] != SCHEMA:
        problems.append(f"report schema must be {SCHEMA}")
    if report["suite_sha256"] != hashlib.sha256(suite).hexdigest():
        problems.append("report must use the tested conversation suite")
    if report["collector"] != {"commit": commit, "source_sha256": source_sha256, "dirty": False}:
        problems.append("panel must run on the clean tested commit and source digest")
    if not data_version or report["archive"] != data_version:
        problems.append("panel must run on the evaluation archive")
    # Providers name one model under different prefixes, such as `deepseek/` or `opencode-go/`.
    if not model or report["profile"].rsplit("/")[-1] != model.rsplit("/")[-1]:
        problems.append("panel must use the deployed chat model")
    if report["errors"] or report["meets_fan_bar"] is not True:
        problems.append("report does not meet its own conversation bar")
    ids = [f"{group}-{n:02}" for group in AUDIENCES for n in range(1, CASES_PER_AUDIENCE + 1)]
    if list(json.loads(suite)) != list(AUDIENCES):
        problems.append("tested suite must contain every audience")
    runs = report["runs"]
    if (
        len(runs) < MIN_RUNS
        or report["expected_runs"] != len(runs)
        or len({run["run_id"] for run in runs}) != len(runs)
    ):
        problems.append(f"at least {MIN_RUNS} distinct complete runs required")
    for run in runs:
        problems.extend(f"{run['run_id']}: {item}" for item in _run_problems(run, ids))
    return problems


def _run_problems(run: dict[str, Any], ids: list[str]) -> list[str]:
    verdicts, complete = run["verdicts"], run["complete"]
    if (
        run["errors"]
        or set(verdicts) != set(ids)
        or set(verdicts.values()) - {"pass", "fail", "fabrication"}
        or complete != dict.fromkeys(ids, True)
    ):
        return ["every conversation must complete and have one review"]
    problems = []
    invented = [case_id for case_id in ids if verdicts[case_id] == "fabrication"]
    if invented:
        problems.append(f"invented facts in {', '.join(invented)}")
    for group in AUDIENCES:
        passed = sum(verdicts[i] == "pass" for i in ids if i.startswith(f"{group}-"))
        if passed < MIN_PASS:
            problems.append(
                f"{group} passed {passed} of {CASES_PER_AUDIENCE} conversations, "
                f"at least {MIN_PASS} required"
            )
    return problems
