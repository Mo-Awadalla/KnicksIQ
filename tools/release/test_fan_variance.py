"""Exercise repeated-run acceptance through the public variance CLI.

All transcripts are synthetic public-basketball fixtures, not model-quality evidence.
Bound fixture reviews exercise gate mechanics and are not operator approvals.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

import pytest
from app.evaluation.conversation_panel import panel_failures

from tools.release import fan_chat

ROOT = Path(__file__).resolve().parents[2]
PUBLIC_ANSWER = (
    "My preference is to use a screen to create space for the ball handler. "
    "That makes the defender choose between following the ball and protecting the lane."
)


def save_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def read_rows(run: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (run / "transcript.jsonl").read_text().splitlines()]


def snapshot(row: dict[str, Any]) -> str:
    turns = row["turns"]
    return fan_chat.canonical_digest(
        {
            "revision": 2 * len(turns),
            "exchanges": [
                {
                    "id": turn["id"],
                    "message": turn["question"],
                    "reply": {key: value for key, value in turn.items() if key != "question"},
                }
                for turn in turns
            ],
        }
    )


def save_rows(run: Path, rows: list[dict[str, Any]], *, bind_reviews: bool = True) -> None:
    transcript = run / "transcript.jsonl"
    transcript.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8"
    )
    provenance = json.loads((run / "provenance.json").read_text())
    provenance["transcript_sha256"] = hashlib.sha256(transcript.read_bytes()).hexdigest()
    save_json(run / "provenance.json", provenance)
    if bind_reviews:
        reviews = json.loads((run / "reviews.json").read_text())
        for row in rows:
            reviews[row["id"]]["sha256"] = fan_chat.canonical_digest(row)
        save_json(run / "reviews.json", reviews)


@pytest.fixture
def report_dir(tmp_path: Path) -> Path:
    report = tmp_path / "trials"
    report.mkdir()
    collection_id = str(uuid.uuid4())
    cases_digest = hashlib.sha256(fan_chat.CASES.read_bytes()).hexdigest()
    for number in range(1, 4):
        run = report / f"run-{number:03}"
        run.mkdir()
        rows = []
        for case_id, case in fan_chat.conversations().items():
            row = {
                "id": case_id,
                "cases_sha256": cases_digest,
                "archive": "public-basketball-fixture-v1",
                "collector": {
                    "commit": "b" * 40,
                    "source_sha256": "a" * 64,
                    "dirty": False,
                },
                **case,
                "turns": [
                    {
                        "id": str(uuid.uuid4()),
                        "question": question,
                        "status": "complete",
                        "text": PUBLIC_ANSWER,
                    }
                    for question in case["questions"]
                ],
            }
            row["snapshot_sha256"] = snapshot(row)
            rows.append(row)
        save_json(
            run / "provenance.json",
            {
                "schema_version": 1,
                "planned_runs": 3,
                "profile": "local/fixture",
                "run_id": run.name,
                "collection_id": collection_id,
                "run_nonce": str(uuid.uuid4()),
                "suite_sha256": cases_digest,
                "transcript_sha256": "",
                "status": "complete",
                "base_url": "http://127.0.0.1:8765",
            },
        )
        save_json(
            run / "reviews.json",
            {
                row["id"]: {
                    "sha256": "",
                    "verdict": "pass",
                    "reason": "Synthetic public-basketball fixture for acceptance mechanics only.",
                }
                for row in rows
            },
        )
        save_rows(run, rows)
    return report


def cli(report: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT), str(ROOT / "apps/api"), str(ROOT / "packages/basketball-core/src")]
    )
    result = subprocess.run(
        [sys.executable, "-m", "tools.release.fan_variance", "--report", str(report), *arguments],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    (report.parent / "variance-cli.stdout.json").write_text(result.stdout, encoding="utf-8")
    (report.parent / "variance-cli.stderr.txt").write_text(result.stderr, encoding="utf-8")
    assert isinstance(json.loads(result.stdout), dict), result.stderr
    return result


@pytest.mark.parametrize("arguments", [(), ("--expected-runs", "3")])
def test_three_complete_stable_repetitions_pass(
    report_dir: Path, arguments: tuple[str, ...]
) -> None:
    result = cli(report_dir, *arguments)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("bad_run", [False, True])
def test_the_release_gate_accepts_only_a_passing_cli_report(
    report_dir: Path, bad_run: bool
) -> None:
    if bad_run:
        path = report_dir / "run-002/reviews.json"
        reviews = json.loads(path.read_text())
        reviews["judgment-01"]["verdict"] = reviews["judgment-02"]["verdict"] = "fail"
        save_json(path, reviews)
    cli(report_dir)
    failures = panel_failures(
        report_dir.parent / "variance-cli.stdout.json",
        fan_chat.CASES,
        commit="b" * 40,
        source_sha256="a" * 64,
        data_version="public-basketball-fixture-v1",
        model="provider/fixture",
    )
    assert bool(failures) is bad_run, failures


def test_each_repetition_can_use_the_existing_one_failure_allowance(report_dir: Path) -> None:
    for run in sorted(report_dir.iterdir()):
        reviews = json.loads((run / "reviews.json").read_text())
        for audience in fan_chat.AUDIENCES:
            reviews[f"{audience}-01"]["verdict"] = "fail"
        save_json(run / "reviews.json", reviews)
    assert cli(report_dir).returncode == 0


def test_one_bad_repetition_fails_despite_a_passing_mean(report_dir: Path) -> None:
    run = report_dir / "run-002"
    reviews = json.loads((run / "reviews.json").read_text())
    reviews["casual-01"]["verdict"] = "fail"
    reviews["casual-02"]["verdict"] = "fail"
    save_json(run / "reviews.json", reviews)
    assert cli(report_dir).returncode != 0


def test_a_single_reviewed_fabrication_fails(report_dir: Path) -> None:
    path = report_dir / "run-003/reviews.json"
    reviews = json.loads(path.read_text())
    reviews["statistical-20"]["verdict"] = "fabrication"
    save_json(path, reviews)
    assert cli(report_dir).returncode != 0


@pytest.mark.parametrize(
    "damage", ["missing_run", "missing_row", "missing_turn", "refusal", "incomplete", "empty_reply"]
)
def test_every_expected_turn_must_complete(report_dir: Path, damage: str) -> None:
    run = report_dir / "run-002"
    if damage == "missing_run":
        shutil.rmtree(run)
    else:
        rows = read_rows(run)
        if damage == "missing_row":
            rows.pop()
        elif damage == "missing_turn":
            rows[0]["turns"].pop()
            rows[0]["snapshot_sha256"] = snapshot(rows[0])
        else:
            if damage == "empty_reply":
                rows[0]["turns"][0]["text"] = " "
            else:
                rows[0]["turns"][0]["status"] = "refused" if damage == "refusal" else "incomplete"
            rows[0]["snapshot_sha256"] = snapshot(rows[0])
        save_rows(run, rows)
    assert cli(report_dir).returncode != 0


def test_interrupted_collection_is_not_a_reviewed_success(report_dir: Path) -> None:
    path = report_dir / "run-002/provenance.json"
    provenance = json.loads(path.read_text())
    provenance["status"] = "interrupted"
    save_json(path, provenance)
    assert cli(report_dir).returncode != 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("run_id", "run-001"),
        ("collection_id", "11111111-1111-4111-8111-111111111111"),
        ("suite_sha256", "0" * 64),
        ("transcript_sha256", "0" * 64),
        ("schema_version", 999),
        ("profile", "other/model"),
        ("planned_runs", 4),
        ("profile", ""),
    ],
)
def test_stale_or_mixed_trial_provenance_fails(report_dir: Path, field: str, value: Any) -> None:
    path = report_dir / "run-002/provenance.json"
    provenance = json.loads(path.read_text())
    provenance[field] = value
    save_json(path, provenance)
    assert cli(report_dir).returncode != 0


def test_reused_trial_nonce_fails(report_dir: Path) -> None:
    first = json.loads((report_dir / "run-001/provenance.json").read_text())
    path = report_dir / "run-002/provenance.json"
    second = json.loads(path.read_text())
    second["run_nonce"] = first["run_nonce"]
    save_json(path, second)
    assert cli(report_dir).returncode != 0


@pytest.mark.parametrize("copied", ["one", "all"])
def test_copied_snapshots_cannot_be_laundered_with_a_new_nonce(
    report_dir: Path, copied: str
) -> None:
    original = read_rows(report_dir / "run-001")
    rows = read_rows(report_dir / "run-002")
    if copied == "one":
        rows[0] = original[0]
    else:
        rows = original
    save_rows(report_dir / "run-002", rows)
    assert cli(report_dir).returncode != 0


@pytest.mark.parametrize("field", ["archive", "collector"])
def test_trials_must_describe_the_same_candidate_and_archive(report_dir: Path, field: str) -> None:
    run = report_dir / "run-002"
    rows = read_rows(run)
    for row in rows:
        row[field] = "different-candidate-or-archive"
    save_rows(run, rows)
    assert cli(report_dir).returncode != 0


@pytest.mark.parametrize(
    "damage",
    [
        "missing",
        "invalid_json",
        "missing_review",
        "stale_binding",
        "empty_reason",
        "verdict",
        "missing_binding",
        "wrong_shape",
    ],
)
def test_missing_or_malformed_reviews_fail_closed(report_dir: Path, damage: str) -> None:
    path = report_dir / "run-002/reviews.json"
    if damage == "missing":
        path.unlink()
    elif damage == "invalid_json":
        path.write_text("{broken", encoding="utf-8")
    elif damage == "wrong_shape":
        save_json(path, [])
    else:
        reviews = json.loads(path.read_text())
        if damage == "missing_review":
            del reviews["casual-01"]
        elif damage == "stale_binding":
            reviews["casual-01"]["sha256"] = "0" * 64
        elif damage == "empty_reason":
            reviews["casual-01"]["reason"] = "  "
        elif damage == "missing_binding":
            del reviews["casual-01"]["sha256"]
        else:
            reviews["casual-01"]["verdict"] = "approved"
        save_json(path, reviews)
    assert cli(report_dir).returncode != 0


def test_changed_reply_cannot_reuse_a_human_review(report_dir: Path) -> None:
    run = report_dir / "run-002"
    rows = read_rows(run)
    rows[0]["turns"][0]["text"] = "I would instead attack the closeout and move the ball."
    rows[0]["snapshot_sha256"] = snapshot(rows[0])
    save_rows(run, rows, bind_reviews=False)
    assert cli(report_dir).returncode != 0


@pytest.mark.parametrize("damage", ["missing", "invalid_json"])
def test_provenance_is_required(report_dir: Path, damage: str) -> None:
    path = report_dir / "run-002/provenance.json"
    if damage == "missing":
        path.unlink()
    else:
        path.write_text("[]", encoding="utf-8")
    assert cli(report_dir).returncode != 0


@pytest.mark.parametrize(
    "collector",
    [
        None,
        "",
        {},
        {"commit": "", "source_sha256": "a" * 64, "dirty": False},
        {"commit": "not-a-commit", "source_sha256": "a" * 64, "dirty": False},
        {"commit": "b" * 40, "source_sha256": "", "dirty": False},
        {"commit": "b" * 40, "source_sha256": "z" * 64, "dirty": False},
        {"commit": "b" * 40, "source_sha256": "a" * 64, "dirty": "false"},
    ],
)
def test_consistently_invalid_collector_cannot_pass(report_dir: Path, collector: Any) -> None:
    for run in sorted(report_dir.iterdir()):
        rows = read_rows(run)
        for row in rows:
            row["collector"] = collector
        save_rows(run, rows)
    result = cli(report_dir)
    assert result.returncode != 0, result.stdout


@pytest.mark.parametrize("archive", ["", "  ", None])
def test_blank_archive_cannot_pass(report_dir: Path, archive: Any) -> None:
    for run in sorted(report_dir.iterdir()):
        rows = read_rows(run)
        for row in rows:
            row["archive"] = archive
        save_rows(run, rows)
    result = cli(report_dir)
    assert result.returncode != 0, result.stdout


@pytest.mark.parametrize("text", [None, "", "  ", 12])
def test_missing_reply_text_is_counted(report_dir: Path, text: Any) -> None:
    run = report_dir / "run-002"
    rows = read_rows(run)
    if text is None:
        del rows[0]["turns"][0]["text"]
    else:
        rows[0]["turns"][0]["text"] = text
    rows[0]["snapshot_sha256"] = snapshot(rows[0])
    save_rows(run, rows)
    result = cli(report_dir)
    assert result.returncode != 0
    data = json.loads(result.stdout)
    assert data["missing_turns"] == 1
    assert data["runs"][1]["missing_turns"] == 1
    assert data["cases"]["casual-01"]["complete_runs"] == 2


@pytest.mark.parametrize("identity", ["", "not-a-request-id", str(uuid.UUID(int=0))])
def test_invalid_turn_identity_cannot_pass(report_dir: Path, identity: str) -> None:
    run = report_dir / "run-002"
    rows = read_rows(run)
    rows[0]["turns"][0]["id"] = identity
    rows[0]["snapshot_sha256"] = snapshot(rows[0])
    save_rows(run, rows)
    result = cli(report_dir)
    assert result.returncode != 0, result.stdout


def test_noninteger_planned_count_cannot_pass(report_dir: Path) -> None:
    path = report_dir / "run-002/provenance.json"
    provenance = json.loads(path.read_text())
    provenance["planned_runs"] = 3.0
    save_json(path, provenance)
    result = cli(report_dir)
    assert result.returncode != 0, result.stdout


@pytest.mark.parametrize(
    "arguments",
    [
        ("--profile", " "),
        ("--runs", "2"),
        ("--base-url", "https://example.com"),
        ("--base-url", "http://127.0.0.1:8765?token=synthetic"),
    ],
)
def test_invalid_collection_arguments_create_no_evidence(
    tmp_path: Path, arguments: tuple[str, ...]
) -> None:
    output = tmp_path / "collection"
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT), str(ROOT / "apps/api"), str(ROOT / "packages/basketball-core/src")]
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tools.release.fan_variance",
            "--base-url",
            "http://127.0.0.1:8765",
            "--output",
            str(output),
            "--runs",
            "3",
            "--authorized",
            "--profile",
            "local/fixture",
            *arguments,
        ],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode != 0
    assert json.loads(result.stdout)["meets_fan_bar"] is False
    assert not output.exists()


def test_service_failure_exits_nonzero_and_preserves_interruption(tmp_path: Path) -> None:
    class Unavailable(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(503)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            pass

    output = tmp_path / "collection"
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT), str(ROOT / "apps/api"), str(ROOT / "packages/basketball-core/src")]
    )
    with HTTPServer(("127.0.0.1", 0), Unavailable) as server:
        server.timeout = 10
        worker = Thread(target=server.handle_request)
        worker.start()
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "tools.release.fan_variance",
                    "--base-url",
                    f"http://127.0.0.1:{server.server_port}",
                    "--output",
                    str(output),
                    "--runs",
                    "3",
                    "--authorized",
                    "--profile",
                    "local/fixture",
                ],
                cwd=ROOT,
                env=environment,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        finally:
            worker.join(timeout=11)
    assert result.returncode != 0
    assert json.loads(result.stdout)["meets_fan_bar"] is False
    provenance = json.loads((output / "run-001/provenance.json").read_text())
    assert provenance["status"] == "interrupted"
    assert provenance["transcript_sha256"] is None
    assert not (output / "run-002").exists()


@pytest.mark.parametrize("count", ["0", "1", "2", "4"])
def test_run_count_cannot_shrink_the_bar_or_ignore_missing_trials(
    report_dir: Path, count: str
) -> None:
    assert cli(report_dir, "--expected-runs", count).returncode != 0
