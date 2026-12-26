"""Fail-closed code release evidence gate and generated owner review view.

The gate certifies one application commit. The nightly publisher validates and activates
season data on its own, so a record never selects, approves or restores a live archive.
`evaluation_archive` names only the frozen archive the answers were scored against.

Run: python -m app.services.release_evidence PATH [--render]
This command never deploys, approves evidence, or promotes retrieval aliases.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import yaml
from app.evaluation.conversation_panel import panel_failures
from app.services.release_evaluation import scorer_failures

REQUIRED_CHECKS = (
    "evaluation",
    "evaluation_services_disabled",
    "fan_conversations",
    "production_router_contracts",
    "backend",
    "frontend",
    "migrations_loader",
    "security",
    "desktop_mobile_keyboard",
    "accessibility",
    "warm_load",
    "conversation_protocol",
    "rollback_snapshot",
)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_record(
    record: dict[str, Any], root: Path, *, tested_root: Path | None = None
) -> list[str]:
    failures = []
    commit = record.get("tested_commit")
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        failures.append("missing exact tested Git commit")
    identity = _tested_identity(tested_root)
    if identity is not None and identity.get("commit") != commit:
        failures.append("checked-out commit does not match tested commit")
    model = None
    try:
        blueprint = yaml.safe_load(((tested_root or root) / "render.yaml").read_text())
        api = next(
            service for service in blueprint["services"] if service["name"] == "knicksiq-api"
        )
        deployed = {item["key"]: item.get("value") for item in api["envVars"]}
        model = deployed.get("AI_CHAT_MODEL")
        allowed = json.loads(deployed.get("OPENROUTER_ALLOWED_MODELS", "[]"))
        if (
            str(deployed.get("OPENROUTER_MONTHLY_CUTOFF_USD")) != "2"
            or not model
            or not isinstance(allowed, list)
            or model not in allowed
        ):
            failures.append("deployment blueprint requires $2 cutoff and allowlisted chat model")
    except (OSError, ValueError, TypeError, KeyError, StopIteration, yaml.YAMLError):
        failures.append("deployment blueprint missing or invalid")
    hashes = record.get("hashes", {})
    archive = record.get("evaluation_archive", {})
    for name in ("bundle", "evaluation"):
        if not re.fullmatch(r"[0-9a-f]{64}", str(hashes.get(name, ""))):
            failures.append(f"missing {name} hash")
    if hashes.get("bundle") != archive.get("bundle_sha256"):
        failures.append("evaluation_archive: bundle hash must match the scored archive bundle")
    evidence = record.get("checks", {})
    if hashes.get("evaluation") != evidence.get("evaluation", {}).get("sha256"):
        failures.append("evaluation: evaluation hash must be the scorer report content hash")
    questions = (tested_root or root) / "apps/api/app/evaluation/questions.jsonl"
    for name in REQUIRED_CHECKS:
        item = evidence.get(name, {})
        if item.get("status") != "passed" or item.get("tested_commit") != commit:
            failures.append(f"{name}: missing passing evidence for tested commit")
            continue
        path = root / str(item.get("path", ""))
        if not path.is_file() or sha256(path) != item.get("sha256"):
            failures.append(f"{name}: evidence content hash mismatch or missing file")
        elif name == "evaluation_services_disabled":
            if not _verified_outage(path, questions, commit, archive.get("data_version")):
                failures.append(f"{name}: all 120 interruptions and recoveries must be verified")
        elif name == "fan_conversations":
            failures.extend(
                f"{name}: {problem}"
                for problem in panel_failures(
                    path,
                    (tested_root or root) / "tools/release/fan_conversations.json",
                    commit=commit,
                    source_sha256=record.get("candidate", {}).get("source_sha256"),
                    data_version=archive.get("data_version"),
                    model=model,
                )
            )
        elif name == "evaluation":
            failures.extend(
                scorer_failures(
                    path,
                    questions,
                    commit=commit,
                    data_version=archive.get("data_version"),
                    source_sha256=record.get("candidate", {}).get("source_sha256"),
                    tested_identity=identity,
                )
            )
    load = evidence.get("warm_load", {}).get("metrics", {})
    if not (
        load.get("concurrency") == 10
        and 0 < load.get("archive_p95_ms", 1000) < 1000
        and 0 < load.get("analyst_p95_ms", 4000) < 4000
        and 0 <= load.get("error_rate", 1) < 0.01
    ):
        failures.append("warm latency/concurrency/error gates not met")
    accessibility = evidence.get("accessibility", {}).get("metrics", {})
    if accessibility.get("serious") != 0 or accessibility.get("critical") != 0:
        failures.append("accessibility: zero serious/critical findings required")
    for name in ("evaluation_labels", "launch"):
        approval = record.get("approvals", {}).get(name, {})
        path = root / str(approval.get("path", ""))
        if (
            not approval.get("owner")
            or not approval.get("approved_at")
            or not path.is_file()
            or sha256(path) != approval.get("sha256")
        ):
            failures.append(f"{name}: missing owner approval bound to content")
        elif name == "launch" and not _launch_names_commit(path, commit):
            failures.append("launch: owner approval must name the tested commit")
    rollback = record.get("rollback", {})
    if not all(rollback.get(key) for key in ("api_deployment", "web_deployment")):
        failures.append("missing coordinated rollback targets")
    return failures


def _launch_names_commit(path: Path, commit: str | None) -> bool:
    """A launch approval covers one commit, so an earlier approval cannot be reused."""
    try:
        approval = json.loads(path.read_bytes())
    except ValueError:
        return False
    return (
        isinstance(approval, dict)
        and approval.get("approved") is True
        and bool(commit)
        and approval.get("tested_commit") == commit
    )


def _tested_identity(tested_root: Path | None) -> dict[str, Any] | None:
    """The deployable checkout must be the exact clean source the scorer evaluated."""
    if tested_root is None:
        return None
    from app.evaluation.candidate_identity import candidate_identity

    try:
        return candidate_identity(tested_root.resolve())
    except RuntimeError:
        return {"unidentifiable": str(tested_root)}


def _verified_outage(path: Path, questions: Path, commit: str | None, version: str | None) -> bool:
    from app.evaluation.labels import load_questions

    try:
        rows, digest = load_questions(questions)
        report = json.loads(path.read_bytes())
        return (
            report["schema"] == "provider-outage-v1"
            and report["tested_commit"] == commit
            and report["questions_sha256"] == digest
            and len(rows) == 120
            and bool(version)
            and report["data_version"] == version
            and report["cases"].keys() == {row["id"] for row in rows}
            and all(
                case["interrupted"] is True and case["recovered"] is True
                for case in report["cases"].values()
            )
        )
    except (OSError, AttributeError, TypeError, ValueError, KeyError):
        return False


def render(record: dict[str, Any], failures: list[str]) -> str:
    return "\n".join(
        [
            "# Release evidence",
            "",
            f"Record: `{record['id']}`",
            f"Tested commit: `{record.get('tested_commit') or 'unverified'}`",
            f"Deployment gate: **{'BLOCKED' if failures else 'eligible for manual deployment'}**",
            "",
            "Generated from release-record.json; this view is not approval evidence.",
            "",
            *[f"- {failure}" for failure in failures],
            "",
            "This record certifies application code only. The nightly publisher validates and",
            "activates season data separately. The evaluation archive is a frozen scoring input,",
            "not the live archive. Unresolved checks block release.",
            "",
            "Render rebuilds the tested commit. Artifacts are not claimed identical to CI builds.",
            "Rollback restores the API and web deployments, not atomically. It never changes data.",
            "Stop promotion and alert the owner on any restoration failure.",
            "",
        ]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument(
        "--tested-root", type=Path, help="Clean application checkout to be deployed"
    )
    parser.add_argument("--render", action="store_true")
    args = parser.parse_args()
    record = json.loads(args.record.read_text())
    failures = validate_record(record, args.root, tested_root=args.tested_root or args.root)
    if args.render:
        args.record.with_suffix(".md").write_text(render(record, failures))
    print(json.dumps({"eligible": not failures, "failures": failures}, indent=2))
    raise SystemExit(bool(failures))


if __name__ == "__main__":
    main()
