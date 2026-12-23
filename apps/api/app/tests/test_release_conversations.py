"""The code release gate recomputes the fan conversation bar from per-run verdicts."""

import hashlib
import json

import pytest
from app.evaluation.conversation_panel import AUDIENCES, panel_failures

COMMIT = "a" * 40
SOURCE = "c" * 64
VERSION = "2025-26.20260928.1"
MODEL = "deepseek/deepseek-v4.1-flash"


def _suite(root):
    path = root / "fan_conversations.json"
    path.write_text(
        json.dumps(
            {
                group: [[f"t{n}", "c", f"{group} {n}?", "why"] for n in range(20)]
                for group in AUDIENCES
            }
        )
    )
    return path


def _report(suite):
    ids = [f"{group}-{n:02}" for group in AUDIENCES for n in range(1, 21)]
    return {
        "schema": "fan-conversation-report-v1",
        "suite_sha256": hashlib.sha256(suite.read_bytes()).hexdigest(),
        "archive": VERSION,
        "collector": {"commit": COMMIT, "source_sha256": SOURCE, "dirty": False},
        "profile": "opencode-go/deepseek-v4.1-flash",
        "expected_runs": 3,
        "errors": [],
        "runs": [
            {
                "run_id": f"run-{n:03}",
                "errors": [],
                "complete": dict.fromkeys(ids, True),
                "verdicts": dict.fromkeys(ids, "pass"),
            }
            for n in range(1, 4)
        ],
        "meets_fan_bar": True,
    }


def _failures(tmp_path, mutate=lambda _: None):
    suite = _suite(tmp_path)
    report = _report(suite)
    mutate(report)
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    return panel_failures(
        path,
        suite,
        commit=COMMIT,
        source_sha256=SOURCE,
        data_version=VERSION,
        model=MODEL,
    )


def test_one_failed_conversation_per_audience_is_allowed(tmp_path):
    def one_each(report):
        for run in report["runs"]:
            run["verdicts"].update({f"{group}-01": "fail" for group in AUDIENCES})

    assert _failures(tmp_path, one_each) == []


@pytest.mark.parametrize("audience", AUDIENCES)
def test_two_failures_for_one_audience_in_one_run_block(tmp_path, audience):
    def two(report):
        report["runs"][1]["verdicts"].update({f"{audience}-01": "fail", f"{audience}-02": "fail"})

    assert _failures(tmp_path, two) == [
        f"run-002: {audience} passed 18 of 20 conversations, at least 19 required"
    ]


def test_one_invented_fact_blocks(tmp_path):
    def invented(report):
        report["runs"][2]["verdicts"]["judgment-20"] = "fabrication"

    assert "run-003: invented facts in judgment-20" in _failures(tmp_path, invented)


def _incomplete(report):
    report["runs"][0]["complete"]["casual-01"] = False


def _unreviewed(report):
    del report["runs"][0]["verdicts"]["casual-01"]


def _unknown_verdict(report):
    report["runs"][0]["verdicts"]["casual-01"] = "approved"


def _two_runs(report):
    report["runs"].pop()
    report["expected_runs"] = 2


def _dropped_run(report):
    report["runs"].pop()


def _repeated_run(report):
    report["runs"][1]["run_id"] = "run-001"


def _run_error(report):
    report["runs"][0]["errors"] = ["ValueError: Invalid or stale run provenance"]


@pytest.mark.parametrize(
    "mutate",
    [
        _incomplete,
        _unreviewed,
        _unknown_verdict,
        _two_runs,
        _dropped_run,
        _repeated_run,
        _run_error,
        lambda r: r.update(errors=["Runs must belong to one collection batch"]),
        lambda r: r.update(suite_sha256="0" * 64),
        lambda r: r.update(archive="2026-27.live"),
        lambda r: r.update(profile="opencode-go/another-model"),
        lambda r: r.update(schema="other"),
        lambda r: r["collector"].update(commit="f" * 40),
        lambda r: r["collector"].update(source_sha256="9" * 64),
        lambda r: r["collector"].update(dirty=True),
        lambda r: r.update(meets_fan_bar=False),
        lambda r: r.pop("runs"),
        lambda r: r.update(runs=None),
    ],
)
def test_stale_partial_or_mismatched_panels_block(tmp_path, mutate):
    assert _failures(tmp_path, mutate)


@pytest.mark.parametrize("content", [None, "{broken", "[]"])
def test_unreadable_reports_block(tmp_path, content):
    path = tmp_path / "report.json"
    if content is not None:
        path.write_text(content)
    assert panel_failures(
        path,
        _suite(tmp_path),
        commit=COMMIT,
        source_sha256=SOURCE,
        data_version=VERSION,
        model=MODEL,
    ) == ["pinned conversation report missing or malformed"]
