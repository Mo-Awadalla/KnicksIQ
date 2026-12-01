import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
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
    from app.evaluation import labels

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
            "candidate": {"data_version": "archive-v1"},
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
    assert any(item.startswith("evaluation: internal_evidence_grounding") for item in failures)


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
