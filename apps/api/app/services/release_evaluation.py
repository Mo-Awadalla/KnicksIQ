"""Verify the pinned evaluation scorer report cited by a release record.

Copied metrics never pass: every gate is recomputed from the scorer's own numerators
over fixed denominators, and the report must bind the exact clean candidate source,
the candidate archive release and the immutable tested question set.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from app.evaluation.labels import load_questions
from app.evaluation.scoring import SCHEMA
from app.evaluation.scoring_metrics import GATE_THRESHOLDS

QUESTION_COUNT = 120
SEMANTIC_COUNT = 50
ANSWER_CASES = 58
DENOMINATORS = {
    "disposition_accuracy": QUESTION_COUNT,
    "correct_abstention": 62,
    "legacy_semantic_behavior_accuracy": SEMANTIC_COUNT,
    "narrative_recall_at_5": 20,
}
NARRATIVE_SCHEMA = "narrative-retrieval-report-v1"


def scorer_failures(
    report_path: Path,
    questions_path: Path,
    *,
    commit: str | None,
    data_version: str | None,
    source_sha256: str | None,
    tested_identity: dict[str, Any] | None = None,
) -> list[str]:
    try:
        report = json.loads(report_path.read_bytes())
        rows, digest = load_questions(questions_path)
        expected = {"commit": commit, "source_sha256": source_sha256, "dirty": False}
        problems = _report_problems(report, rows, digest, data_version)
        if report["profile"]["candidate"] != expected or not re.fullmatch(
            r"[0-9a-f]{64}", str(source_sha256)
        ):
            problems.append("report candidate must be the clean tested commit and source digest")
        if tested_identity is not None and tested_identity != expected:
            problems.append("tested checkout source differs from the scored candidate")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
        problems = ["pinned scorer report missing or malformed"]
    return [f"evaluation: {problem}" for problem in problems]


def _report_problems(
    report: dict[str, Any], rows: list[dict[str, Any]], digest: str, data_version: str | None
) -> list[str]:
    problems = []
    if report["schema"] != SCHEMA:
        problems.append(f"report schema must be {SCHEMA}")
    if report["release_blocked"] is not False or report["blockers"] != []:
        problems.append("scorer report is release-blocked")
    dataset, ids = report["dataset"], {str(row["id"]) for row in rows}
    cases = [case["id"] for case in report["cases"]]
    if not (
        len(rows) == QUESTION_COUNT
        and dataset["questions_sha256"] == digest
        and dataset["case_count"] == QUESTION_COUNT
        and len(cases) == QUESTION_COUNT
        and set(cases) == ids
    ):
        problems.append("report must score each of the 120 immutable tested questions once")
    if not (
        dataset["owner_approved"] == QUESTION_COUNT
        and dataset["frozen"] is True
        and dataset["labels_digest_status"] == "verified"
    ):
        problems.append("all 120 reviewed labels must be owner-approved, frozen and verified")
    semantic = report["semantic"]
    if not (
        dataset["semantic_case_count"] == SEMANTIC_COUNT
        and semantic["cases"] == SEMANTIC_COUNT
        and len(set(semantic["case_ids"])) == SEMANTIC_COUNT
        and set(semantic["case_ids"]) <= ids
    ):
        problems.append("all 50 original semantic cases required")
    mapping = report["mapping"]
    if (
        not data_version
        or mapping["version"] != data_version
        or mapping["unmapped_canonical_references"] != 0
    ):
        problems.append("report must score the candidate archive release")
    profile = report["profile"]
    if not (
        profile["name"] == "service"
        and profile["scope"] == "provider"
        and profile["attested"] is True
        and profile["proofs_verified"] == QUESTION_COUNT
        and profile["proofs_missing"] == 0
        and profile["cases_observed"] == QUESTION_COUNT
        and all(
            profile[key] == []
            for key in ("failures", "cases_missing", "duplicates", "unknown_cases")
        )
    ):
        problems.append("report must come from an attested provider run proving every case")
    for name, threshold in GATE_THRESHOLDS.items():
        if not _gate_passes(report["metrics"].get(name), report["gates"].get(name), name):
            denominator = DENOMINATORS.get(name, ANSWER_CASES)
            problems.append(f"{name} must be >= {threshold} over {denominator} cases")
    narrative = report["narrative"]
    if not (
        narrative["schema"] == NARRATIVE_SCHEMA
        and narrative["cases_expected"] == narrative["cases_observed"] == 20
        and all(narrative[key] == [] for key in ("missing", "duplicates", "unknown", "blockers"))
        and narrative["gate"]["status"] == "pass"
        and narrative["release_blocked"] is False
        and len(narrative["cases"]) == 20
        and len({case["case_id"] for case in narrative["cases"]}) == 20
        and all(case["case_id"] and case["valid"] is True for case in narrative["cases"])
        and narrative["metrics"]["narrative_recall_at_5"]
        == report["metrics"]["narrative_recall_at_5"]
    ):
        problems.append("20 complete, distinct, valid narrative retrieval cases required")
    return problems


def _gate_passes(metric: Any, gate: Any, name: str) -> bool:
    threshold = GATE_THRESHOLDS[name]
    denominator = DENOMINATORS.get(name, ANSWER_CASES)
    if not isinstance(metric, dict) or not isinstance(gate, dict):
        return False
    numerator, value = metric.get("numerator"), metric.get("value")
    if (
        not isinstance(numerator, (int, float))
        or not isinstance(value, (int, float))
        or isinstance(numerator, bool)
        or isinstance(value, bool)
    ):
        return False
    return (
        gate.get("status") == "pass"
        and gate.get("threshold") == threshold
        and gate.get("blocked_by") == []
        and gate.get("value") == value
        and metric.get("status") == "measured"
        and metric.get("blockers") == []
        and metric.get("denominator") == denominator
        and 0 <= numerator <= denominator
        and numerator / denominator >= threshold
        and math.isclose(value, numerator / denominator)
    )
