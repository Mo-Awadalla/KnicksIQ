import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
from app.evaluation import labels
from app.evaluation.conversation_panel import AUDIENCES
from app.evaluation.scoring_metrics import GATE_THRESHOLDS
from app.services.release_evidence import validate_record


def test_empty_evidence_fails_closed(tmp_path):
    record = tmp_path / "release.json"
    record.write_text("{}")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.services.release_evidence",
            str(record),
            "--root",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 1
    assert json.loads(result.stdout)["eligible"] is False


def test_boolean_status_does_not_replace_hashed_evidence(tmp_path):
    record = {
        "tested_commit": "a" * 40,
        "checks": {
            "backend": {
                "status": "passed",
                "tested_commit": "a" * 40,
                "path": "missing.json",
                "sha256": "b" * 64,
            },
        },
    }
    assert "backend: evidence content hash mismatch or missing file" in validate_record(
        record, tmp_path
    )


@pytest.mark.parametrize("recovered", [True, False])
def test_disabled_provider_gate_requires_interruption_and_recovery(tmp_path, recovered):
    questions = Path(labels.__file__).with_name("questions.jsonl")
    rows, digest = labels.load_questions(questions)
    candidate_questions = tmp_path / "apps/api/app/evaluation/questions.jsonl"
    candidate_questions.parent.mkdir(parents=True)
    candidate_questions.write_bytes(questions.read_bytes())
    artifact = tmp_path / "provider-outage.json"
    artifact.write_text(
        json.dumps(
            {
                "schema": "provider-outage-v1",
                "tested_commit": "a" * 40,
                "questions_sha256": digest,
                "data_version": "archive-v1",
                "cases": {row["id"]: {"interrupted": True, "recovered": recovered} for row in rows},
            }
        )
    )
    failures = validate_record(
        {
            "tested_commit": "a" * 40,
            "evaluation_archive": {"data_version": "archive-v1"},
            "checks": {
                "evaluation_services_disabled": {
                    "status": "passed",
                    "tested_commit": "a" * 40,
                    "path": artifact.name,
                    "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
                }
            },
        },
        tmp_path,
    )
    assert any(item.startswith("evaluation_services_disabled:") for item in failures) != recovered
    assert any(item.startswith("evaluation:") for item in failures)


@pytest.mark.parametrize(
    "cutoff,model,blocked",
    [("2", "approved", False), ("3", "approved", True), ("2", "other", True)],
)
def test_launch_policy_checks_the_deployment_blueprint(tmp_path, cutoff, model, blocked):
    (tmp_path / "render.yaml").write_text(
        "services:\n  - name: knicksiq-api\n    envVars:\n"
        f"      - key: OPENROUTER_MONTHLY_CUTOFF_USD\n        value: '{cutoff}'\n"
        f"      - key: AI_CHAT_MODEL\n        value: {model}\n"
        "      - key: OPENROUTER_ALLOWED_MODELS\n        value: '[\"approved\"]'\n"
    )
    failures = validate_record({}, tmp_path)
    assert any("blueprint" in failure for failure in failures) is blocked


@pytest.mark.parametrize("content", [None, "services: [", "services: []", "null"])
def test_missing_or_invalid_deployment_blueprint_blocks_launch(tmp_path, content):
    if content is not None:
        (tmp_path / "render.yaml").write_text(content)
    assert any("blueprint" in failure for failure in validate_record({}, tmp_path))


COMMIT = "a" * 40
SOURCE = "c" * 64
VERSION = "2025-26.20260928.1"
DENOMINATORS = {
    "disposition_accuracy": 120,
    "correct_abstention": 62,
    "legacy_semantic_behavior_accuracy": 50,
    "narrative_recall_at_5": 20,
}


def _metric(denominator, numerator=None):
    numerator = denominator if numerator is None else numerator
    return {
        "status": "measured",
        "value": numerator / denominator,
        "numerator": numerator,
        "denominator": denominator,
        "blockers": [],
        "failing_cases": [],
    }


def _report(rows, digest):
    ids = [row["id"] for row in rows]
    metrics = {name: _metric(DENOMINATORS.get(name, 58)) for name in GATE_THRESHOLDS}
    return {
        "schema": "evaluation-report-v3",
        "dataset": {
            "questions_sha256": digest,
            "case_count": 120,
            "semantic_case_count": 50,
            "owner_approved": 120,
            "frozen": True,
            "labels_digest_status": "verified",
        },
        "mapping": {"version": VERSION, "unmapped_canonical_references": 0},
        "profile": {
            "name": "service",
            "scope": "provider",
            "attested": True,
            "candidate": {"commit": COMMIT, "source_sha256": SOURCE, "dirty": False},
            "proofs_verified": 120,
            "proofs_missing": 0,
            "cases_observed": 120,
            "cases_missing": [],
            "duplicates": [],
            "unknown_cases": [],
            "failures": [],
        },
        "semantic": {"cases": 50, "case_ids": ids[:50]},
        "narrative": {
            "schema": "narrative-retrieval-report-v1",
            "cases_expected": 20,
            "cases_observed": 20,
            "missing": [],
            "duplicates": [],
            "unknown": [],
            "metrics": {"narrative_recall_at_5": metrics["narrative_recall_at_5"]},
            "gate": {"status": "pass", "blocked_by": []},
            "blockers": [],
            "release_blocked": False,
            "cases": [{"case_id": f"n{i}", "valid": True} for i in range(20)],
        },
        "metrics": metrics,
        "gates": {
            name: {"threshold": threshold, "status": "pass", "value": 1.0, "blocked_by": []}
            for name, threshold in GATE_THRESHOLDS.items()
        },
        "blockers": [],
        "release_blocked": False,
        "cases": [{"id": case_id, "verified": True} for case_id in ids],
    }


def _evaluation_failures(tmp_path, mutate=None, record_mutate=None, tested_root=None):
    source = Path(labels.__file__).with_name("questions.jsonl")
    rows, digest = labels.load_questions(source)
    questions = tmp_path / "apps/api/app/evaluation/questions.jsonl"
    questions.parent.mkdir(parents=True, exist_ok=True)
    questions.write_bytes(source.read_bytes())
    report = _report(rows, digest)
    if mutate:
        mutate(report)
    artifact = tmp_path / "evaluation-report.json"
    artifact.write_text(json.dumps(report))
    artifact_sha = hashlib.sha256(artifact.read_bytes()).hexdigest()
    record = {
        "tested_commit": COMMIT,
        "hashes": {"evaluation": artifact_sha, "bundle": "b" * 64},
        "candidate": {"source_sha256": SOURCE},
        "evaluation_archive": {"data_version": VERSION, "bundle_sha256": "b" * 64},
        "checks": {
            "evaluation": {
                "status": "passed",
                "tested_commit": COMMIT,
                "path": artifact.name,
                "sha256": artifact_sha,
            }
        },
    }
    if record_mutate:
        record_mutate(record)
    failures = validate_record(record, tmp_path, tested_root=tested_root)
    return [item for item in failures if item.startswith(("evaluation:", "evaluation_archive:"))]


def test_pinned_passing_scorer_report_is_accepted(tmp_path):
    assert _evaluation_failures(tmp_path) == []


def _set(path, value):
    def apply(report):
        target = report
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return apply


def _drop_gate(report):
    del report["gates"]["internal_evidence_grounding"]


def _below_threshold(report):
    report["metrics"]["internal_evidence_grounding"]["numerator"] = 54


def _shrunk_denominator(report):
    report["metrics"]["internal_evidence_grounding"] = _metric(57)


def _lowered_threshold(report):
    report["gates"]["paraphrase_quality"]["threshold"] = 0.5
    report["metrics"]["paraphrase_quality"] = _metric(58, 40)


def _missing_case(report):
    report["cases"].pop()


@pytest.mark.parametrize(
    "mutate",
    [
        _set(("schema",), "evaluation-report-v2"),
        _set(("release_blocked",), True),
        _set(("blockers",), [{"code": "labels_not_frozen", "detail": "no freeze manifest"}]),
        _drop_gate,
        _set(("gates", "disposition_accuracy", "status"), "blocked"),
        _below_threshold,
        _shrunk_denominator,
        _lowered_threshold,
        _missing_case,
        _set(("dataset", "questions_sha256"), "e" * 64),
        _set(("dataset", "owner_approved"), 119),
        _set(("mapping", "version"), "2025-26.20260901.1"),
        _set(("profile", "name"), "disabled"),
        _set(("profile", "scope"), "local_fake"),
        _set(("profile", "candidate", "commit"), "f" * 40),
        _set(("profile", "candidate", "dirty"), True),
        _set(("profile", "candidate", "source_sha256"), "9" * 64),
        _set(("profile", "proofs_missing"), 1),
        _set(("narrative", "cases_observed"), 19),
        _set(("narrative", "cases"), [{"case_id": "same", "valid": True}] * 20),
        _set(("metrics", "paraphrase_quality", "blockers"), ["missing review"]),
        _set(("gates", "disposition_accuracy", "value"), 0.0),
        _set(("narrative", "gate", "status"), "blocked"),
        _set(("semantic", "cases"), 49),
    ],
)
def test_scorer_report_contract_violations_block_release(tmp_path, mutate):
    assert _evaluation_failures(tmp_path, mutate)


@pytest.mark.parametrize(
    "record_mutate",
    [
        _set(("hashes", "evaluation"), "0" * 64),
        _set(("hashes", "bundle"), "1" * 64),
        _set(("evaluation_archive", "data_version"), "2025-26.20260901.1"),
        _set(("candidate", "source_sha256"), "2" * 64),
    ],
)
def test_record_identity_must_match_the_scored_candidate(tmp_path, record_mutate):
    assert _evaluation_failures(tmp_path, record_mutate=record_mutate)


def test_copied_passing_metrics_do_not_replace_the_scorer_report(tmp_path):
    def copied(record):
        artifact = tmp_path / "summary.json"
        artifact.write_text(json.dumps({"internal_evidence_grounding": 1.0}))
        digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        record["hashes"]["evaluation"] = digest
        record["checks"]["evaluation"].update(
            path=artifact.name,
            sha256=digest,
            metrics={name: 1.0 for name in GATE_THRESHOLDS}
            | {"grounding_answer_case_count": 58, "query_count": 120, "missing_labels": 0},
        )

    assert _evaluation_failures(tmp_path, record_mutate=copied)


def _git_candidate(root):
    (root / "render.yaml").write_text("services: []\n")
    (root / "apps/api/app").mkdir(parents=True, exist_ok=True)
    (root / "apps/api/app/main.py").write_text("VALUE = 1\n")
    for command in (
        ["init", "-q"],
        ["add", "-A"],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "candidate"],
    ):
        subprocess.run(["git", "-C", str(root), *command], check=True)
    from app.evaluation.candidate_identity import candidate_identity

    return candidate_identity(root)


@pytest.mark.parametrize("edited", [False, True])
def test_deploy_root_must_be_the_exact_scored_source(tmp_path, edited):
    tested = tmp_path / "tested"
    tested.mkdir()
    identity = _git_candidate(tested)
    if edited:
        (tested / "apps/api/app/main.py").write_text("VALUE = 2\n")

    def bind(report):
        report["profile"]["candidate"] = identity

    def bind_record(record):
        record["tested_commit"] = identity["commit"]
        record["checks"]["evaluation"]["tested_commit"] = identity["commit"]
        record["candidate"]["source_sha256"] = identity["source_sha256"]

    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (tested / "apps/api/app/evaluation").mkdir(parents=True)
    source = Path(labels.__file__).with_name("questions.jsonl")
    (tested / "apps/api/app/evaluation/questions.jsonl").write_bytes(source.read_bytes())
    failures = _evaluation_failures(evidence, bind, bind_record, tested_root=tested)
    assert bool(failures) is edited


def _complete_record(root):
    """Every code check, both approvals and app rollback targets, with nothing about live data."""
    source = Path(labels.__file__).with_name("questions.jsonl")
    rows, digest = labels.load_questions(source)
    questions = root / "apps/api/app/evaluation/questions.jsonl"
    questions.parent.mkdir(parents=True, exist_ok=True)
    questions.write_bytes(source.read_bytes())
    (root / "render.yaml").write_text(
        "services:\n  - name: knicksiq-api\n    envVars:\n"
        "      - key: OPENROUTER_MONTHLY_CUTOFF_USD\n        value: '2'\n"
        "      - key: AI_CHAT_MODEL\n        value: approved\n"
        "      - key: OPENROUTER_ALLOWED_MODELS\n        value: '[\"approved\"]'\n"
    )

    def artifact(name, payload):
        path = root / f"{name}.json"
        path.write_text(json.dumps(payload))
        return {"path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    checks = {
        name: {"status": "passed", "tested_commit": COMMIT, **artifact(name, {"check": name})}
        for name in (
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
    }
    checks["accessibility"]["metrics"] = {"serious": 0, "critical": 0}
    checks["warm_load"]["metrics"] = {
        "concurrency": 10,
        "archive_p95_ms": 300,
        "analyst_p95_ms": 1000,
        "archive_first_p95_ms": 200,
        "analyst_first_p95_ms": 200,
        "requests": 20,
        "archive_requests": 10,
        "analyst_requests": 10,
        "archive_error_rate": 0,
        "analyst_error_rate": 0,
        "error_rate": 0,
    }
    load = {
        "schema": "chat-load-v1",
        "mode": "provider",
        "candidate": {"commit": COMMIT, "source_sha256": SOURCE, "dirty": False},
        "data_version": VERSION,
        "passed": True,
        "metrics": checks["warm_load"]["metrics"],
        "samples": [
            dict(
                id=f"{kind}-{i}",
                session=i,
                path=kind,
                route=route,
                calls=calls,
                evidence_available=True,
                first_ms=200,
                settled_ms=elapsed,
            )
            for kind, route, calls, elapsed in (
                ("archive", "direct", 0, 300),
                ("analyst", "draft", 1, 1000),
            )
            for i in range(10)
        ],
    }
    checks["warm_load"].update(artifact("warm_load", load))
    outage = {
        "schema": "provider-outage-v1",
        "tested_commit": COMMIT,
        "questions_sha256": digest,
        "data_version": VERSION,
        "cases": {row["id"]: {"interrupted": True, "recovered": True} for row in rows},
    }
    suite = root / "tools/release/fan_conversations.json"
    suite.parent.mkdir(parents=True)
    suite.write_text(json.dumps({group: [["t", "c", "q", "q"]] * 20 for group in AUDIENCES}))
    case_ids = [f"{group}-{n:02}" for group in AUDIENCES for n in range(1, 21)]
    panel = {
        "schema": "fan-conversation-report-v1",
        "suite_sha256": hashlib.sha256(suite.read_bytes()).hexdigest(),
        "archive": VERSION,
        "collector": {"commit": COMMIT, "source_sha256": SOURCE, "dirty": False},
        "profile": "local/approved",
        "expected_runs": 3,
        "errors": [],
        "runs": [
            {
                "run_id": f"run-{n:03}",
                "errors": [],
                "complete": dict.fromkeys(case_ids, True),
                "verdicts": dict.fromkeys(case_ids, "pass"),
            }
            for n in range(1, 4)
        ],
        "meets_fan_bar": True,
    }
    for name, payload in (
        ("evaluation", _report(rows, digest)),
        ("evaluation_services_disabled", outage),
        ("fan_conversations", panel),
    ):
        checks[name] = {"status": "passed", "tested_commit": COMMIT, **artifact(name, payload)}
    return {
        "tested_commit": COMMIT,
        "hashes": {"evaluation": checks["evaluation"]["sha256"], "bundle": "b" * 64},
        "candidate": {"source_sha256": SOURCE},
        "evaluation_archive": {"data_version": VERSION, "bundle_sha256": "b" * 64},
        "checks": checks,
        "approvals": {
            name: {
                "owner": "owner",
                "approved_at": "2026-12-23T00:00:00Z",
                **artifact(f"{name}-approval", {"approved": True, "tested_commit": COMMIT}),
            }
            for name in ("evaluation_labels", "launch")
        },
        "rollback": {"api_deployment": "dep-api", "web_deployment": "dep-web"},
    }


def test_a_code_release_needs_no_live_data_identity(tmp_path):
    assert validate_record(_complete_record(tmp_path), tmp_path) == []


@pytest.mark.parametrize(
    "approval",
    [
        {"approved": True, "tested_commit": "f" * 40},
        {"approved": True},
        {"approved": False, "tested_commit": COMMIT},
        ["approved"],
    ],
)
def test_launch_approval_must_name_the_released_commit(tmp_path, approval):
    record = _complete_record(tmp_path)
    path = tmp_path / record["approvals"]["launch"]["path"]
    path.write_text(json.dumps(approval))
    record["approvals"]["launch"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    assert validate_record(record, tmp_path) == [
        "launch: owner approval must name the tested commit"
    ]


def test_a_code_release_needs_the_reviewed_fan_conversations(tmp_path):
    record = _complete_record(tmp_path)
    del record["checks"]["fan_conversations"]
    assert validate_record(record, tmp_path) == [
        "fan_conversations: missing passing evidence for tested commit"
    ]


def test_the_conversation_panel_must_use_the_deployed_model(tmp_path):
    record = _complete_record(tmp_path)
    blueprint = tmp_path / "render.yaml"
    blueprint.write_text(blueprint.read_text().replace("approved", "other"))
    assert validate_record(record, tmp_path) == [
        "fan_conversations: panel must use the deployed chat model"
    ]


@pytest.mark.parametrize("target", ["api_deployment", "web_deployment"])
def test_each_application_rollback_target_is_required(tmp_path, target):
    record = _complete_record(tmp_path)
    del record["rollback"][target]
    assert validate_record(record, tmp_path) == ["missing coordinated rollback targets"]
