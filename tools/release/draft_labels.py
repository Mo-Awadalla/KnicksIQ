"""Independently review all 120 fixed questions against a pinned canonical archive.

Produces proposed labels and explicit disagreements, never owner-approved gold.
Does not import the analyst, retrieval pipeline, or evaluation response output.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

# These standalone CLIs also support module execution and file-based loading.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from label_canonical import (
    ALL_STAR_END,
    ALL_STAR_SOURCE,
    Canonical,
)
from label_canonical import (
    digest as digest,
)
from label_case_review import CaseReview

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "release-artifacts/2025-26/release-corrected-unreviewed.json"
QUESTIONS = ROOT / "apps/api/app/evaluation/questions.jsonl"
OUTPUT = ROOT / "docs/release-evidence/evaluation-label-review-20260907"


REGULAR_SEASON_CASES = {
    "exact_statistics": frozenset(range(1, 26)),
    "date_range_last_n": frozenset({1, 2, 3, 5, 7, 8, 10, 11, 12, 13}),
    "comparisons": frozenset(range(1, 16)) - {7},
    "aliases_typos": frozenset({1, 4, 6, 8, 9}),
}


def review_cases(payload, cases):
    archive = Canonical(payload)
    regular = Canonical(payload, season_type="regular")
    common = {
        "season_scope": (
            "2025-26 regular season for unqualified statistical aggregates and relative windows; "
            "explicit dates, game comparisons and narratives retain archive scope"
        ),
        "player_rate_denominator": (
            "appearances with minutes > 0; last N player games means last N appearances"
        ),
        "all_star_boundary": {"date_exclusive": ALL_STAR_END, "source": ALL_STAR_SOURCE},
        "no_api_outputs_used": True,
        "owner_approval": None,
    }
    reviewed = []
    for case in cases:
        category, number = case["id"].rsplit("-", 1)
        canonical = regular if int(number) in REGULAR_SEASON_CASES.get(category, ()) else archive
        reviewed.append(CaseReview(canonical).review_case(case))
    return reviewed, common


def pending_proposal(previous, labels, labels_sha256, payload):
    from enrich_expectations import enrich
    from expectation_subject import Archive

    if previous.get("owner_approval") is not None or previous.get("frozen") is not False:
        raise ValueError("Regeneration requires an unapproved, unfrozen proposal")
    if any(case.get("owner_approved") for case in previous["cases"]):
        raise ValueError("Regeneration cannot rewrite owner-approved cases")
    proposal = json.loads(json.dumps(previous))
    by_id = {label["id"]: label for label in labels}
    if set(by_id) != {case["id"] for case in proposal["cases"]}:
        raise ValueError("Pending proposal and immutable questions have different case IDs")
    for case in proposal["cases"]:
        label = by_id[case["id"]]
        if case["question"] != label["question"]:
            raise ValueError(f"Question changed for {case['id']}")
        case["proposed_expectation"] = label["proposed_label"]
    proposal, _, unresolved, observations, _ = enrich(proposal, Archive(payload))
    changes = []
    for old_case, case in zip(previous["cases"], proposal["cases"], strict=True):
        old = old_case["proposed_expectation"]
        updated = case["proposed_expectation"]
        if old != updated:
            changes.append(
                {
                    "id": case["id"],
                    "disposition_before": old["disposition"],
                    "disposition_after": updated["disposition"],
                    "disposition_requires_adjudication": (
                        old["disposition"] != updated["disposition"]
                    ),
                    "facts_before": old["canonical_facts"],
                    "facts_after": updated["canonical_facts"],
                }
            )
    proposal["candidate"] = None
    proposal["labels_sha256"] = labels_sha256
    proposal["proposed_dispositions"] = dict(
        Counter(case["proposed_expectation"]["disposition"] for case in proposal["cases"])
    )
    return proposal, {
        "status": "pending_owner_adjudication",
        "owner_approval": None,
        "gold_labels_eligible": False,
        "case_count": len(labels),
        "semantic_case_count": sum(
            bool(case["original_semantic_member"]) for case in proposal["cases"]
        ),
        "semantic_case_ids": [
            case["id"] for case in proposal["cases"] if case["original_semantic_member"]
        ],
        "preserved_review_fields": [
            "question",
            "category",
            "original_answerable",
            "original_route",
            "original_semantic_member",
            "semantic_targets",
            "semantic_status",
            "provisional_canonical_support",
            "remaining_owner_decisions",
            "owner_approved",
        ],
        "previous_labels_sha256": previous.get("labels_sha256"),
        "previous_candidate": previous.get("candidate"),
        "candidate_binding": "Unbound working-tree proposal; parent must bind the final candidate.",
        "unresolved": unresolved,
        "observations": observations,
        "changes": changes,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument("--questions", type=Path, default=QUESTIONS)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--previous-review", type=Path)
    args = parser.parse_args()
    raw = args.baseline.read_bytes()
    payload = json.loads(gzip.decompress(raw) if args.baseline.suffix == ".gz" else raw)
    cases = [json.loads(line) for line in args.questions.read_text().splitlines() if line.strip()]
    labels, policy = review_cases(payload, cases)
    identity = {
        "baseline_file_sha256": hashlib.sha256(raw).hexdigest(),
        "canonical_data_sha256": digest(
            {k: v for k, v in payload["data"].items() if k != "reports"}
        ),
        "questions_file_sha256": hashlib.sha256(args.questions.read_bytes()).hexdigest(),
        "data_version": payload["manifest"]["version"],
    }
    for label in labels:
        label.update(identity)
    args.output.mkdir(parents=True, exist_ok=True)
    labels_path = args.output / "labels.jsonl"
    labels_path.write_text(
        "".join(json.dumps(label, sort_keys=True, separators=(",", ":")) + "\n" for label in labels)
    )
    if args.previous_review:
        proposal, changes = pending_proposal(
            json.loads(args.previous_review.read_text()),
            labels,
            hashlib.sha256(labels_path.read_bytes()).hexdigest(),
            payload,
        )
        changes["identity"] = identity
        changes["previous_review_sha256"] = hashlib.sha256(
            args.previous_review.read_bytes()
        ).hexdigest()
        (args.output / "expectation-review-proposed.json").write_text(
            json.dumps(proposal, indent=2) + "\n"
        )
        (args.output / "change-summary.json").write_text(json.dumps(changes, indent=2) + "\n")
    summary = {
        "schema_version": 1,
        "identity": identity,
        "policy": policy,
        "case_count": len(labels),
        "original_category_counts": dict(Counter(c["category"] for c in labels)),
        "proposed_dispositions": dict(Counter(c["proposed_label"]["disposition"] for c in labels)),
        "agent_reviewed": len(labels),
        "owner_approved": 0,
        "gold_labels_eligible": False,
        "labels_file_sha256": hashlib.sha256(labels_path.read_bytes()).hexdigest(),
        "discrepancies": [
            {
                "id": c["id"],
                "question": c["question"],
                "issues": c["discrepancies"],
                "proposed_label": c["proposed_label"],
            }
            for c in labels
            if c["discrepancies"]
        ],
        "blocking_integration_issues": [
            (
                "Canonical NBA IDs must map to verified candidate retrieval evidence IDs; "
                "current runtime IDs may differ."
            ),
            (
                "Accepted phrase variants must be batch-reviewed. Exact English strings and "
                "numeric rounding cannot be inferred from a dry-run answer."
            ),
            (
                "Do not treat clarified questions as removed semantic tests or claim Recall@5"
                " from a smaller replacement set."
            ),
            (
                "Original question, category, answerable and route fields are preserved. "
                "Proposed adjudications do not silently rewrite the evaluation set."
            ),
            (
                "The evaluation harness currently treats all answerable=false cases as "
                "refused and cannot distinguish correct clarification from inappropriate "
                "refusal."
            ),
        ],
    }
    (args.output / "review.json").write_text(json.dumps(summary, indent=2) + "\n")
    lines = [
        "# Evaluation label review",
        "",
        f"All {len(labels)} fixed questions reviewed against canonical rows. "
        "Owner approvals: **0**. Gold-label eligibility: **blocked**.",
        "",
        f"Proposed dispositions: {json.dumps(summary['proposed_dispositions'], sort_keys=True)}.",
        "",
        (
            "Original questions, categories and expected labels are preserved. "
            "Recommendations below are explicit owner adjudications, not relabelled "
            "passing results."
        ),
        "",
        (
            "Player averages use appearances; last-N player windows use appearances "
            "rather than team games. All-Star boundary is after February 15, 2026, "
            "verified against [NBA All-Star](https://www.nba.com/allstar/2026/). All "
            "arithmetic uses canonical archive rows."
        ),
        "",
        (
            "Every factual claim has typed values, metric scope, canonical source IDs and"
            " source-row hashes in labels.jsonl. These IDs still need mapping to the "
            "verified runtime/index; accepted prose variants and rounding are pending "
            "owner batch review."
        ),
        "",
        "| Question | Proposed behavior | Canonical facts / decision |",
        "|---|---|---|",
    ]
    for label in labels:
        p = label["proposed_label"]
        detail = "; ".join(p["required_facts"] or p["notes"])
        lines.append(
            f"| {label['id']}: {label['question']} | {p['disposition']} | "
            f"{detail.replace('|', '/')} |"
        )
    (args.output / "review.md").write_text("\n".join(lines) + "\n")
    print(
        json.dumps(
            {
                k: summary[k]
                for k in (
                    "case_count",
                    "proposed_dispositions",
                    "agent_reviewed",
                    "owner_approved",
                    "labels_file_sha256",
                )
            }
        )
    )


if __name__ == "__main__":
    main()
