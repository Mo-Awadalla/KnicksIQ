"""Exercise the read-only observer with the nightly files and HTTP contracts."""

import json
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest

SOURCE = {"season": "2025-26", "through": "2026-01-02", "games": 30, "game_ids_sha256": "a" * 64}
REPORT = {
    "season": "2025-26",
    "archive_version": "release-42",
    "knicks_games": 30,
    "verified_play_games": 28,
    "games": 450,
    "through": "2026-01-04",
}
LIVE = {
    "status": "ready",
    "data_version": "release-42",
    "archive": {**SOURCE, "play_by_play_games": 28},
}
RUNS = (
    "/repos/team/repo/actions/workflows/stat-radar.yml/runs?event=schedule&branch=main&per_page=1"
)
JOBS = "/repos/team/repo/actions/runs/42/jobs"


@pytest.fixture
def endpoint() -> Iterator[tuple[str, dict[str, dict]]]:
    responses: dict[str, dict] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path not in responses:
                self.send_error(503)
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(responses[self.path]).encode())

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", responses
        finally:
            server.shutdown()
            thread.join()


def observe(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "tools.radar.freshness", *args],
        cwd=Path(__file__).resolve().parents[4],
        capture_output=True,
        text=True,
        timeout=5,
    )


@pytest.mark.parametrize(
    ("live", "report", "error"),
    [
        pytest.param(LIVE, REPORT, None, id="off-day-partial-plays"),
        (
            {**LIVE, "archive": {**LIVE["archive"], "game_ids_sha256": "b" * 64}},
            REPORT,
            "game_ids_sha256",
        ),
        ({**LIVE, "archive": {**LIVE["archive"], "games": 29}}, REPORT, "games"),
        ({**LIVE, "archive": {**LIVE["archive"], "through": "2026-01-01"}}, REPORT, "through"),
        ({**LIVE, "archive": {**LIVE["archive"], "season": "2024-25"}}, REPORT, "season"),
        ({"status": "ready", "data_version": "release-42"}, REPORT, "archive"),
        (LIVE, None, "report.json"),
        (LIVE, {**REPORT, "archive_version": "old"}, "data_version"),
        (LIVE, {**REPORT, "verified_play_games": 29}, "play_by_play_games"),
        (LIVE, {**REPORT, "verified_play_games": None}, "verified_play_games"),
        (None, REPORT, "503"),
    ],
)
def test_publication(tmp_path, endpoint, live, report, error):
    url, responses = endpoint
    directory = tmp_path / SOURCE["season"]
    directory.mkdir()
    (directory / "coverage.json").write_text(json.dumps({"archive": SOURCE}))
    if report:
        (directory / "report.json").write_text(json.dumps(report))
    if live:
        responses["/health/ready"] = live
    result = observe("archive", str(tmp_path), "--api", url)
    if error:
        assert result.returncode == 1 and error in result.stderr, result
    else:
        assert result.returncode == 0, result.stderr
        assert "2026-01-02" in result.stdout and "28/30" in result.stdout


@pytest.mark.parametrize(
    ("age", "conclusion", "proof", "error"),
    [
        (0, "success", "success", None),
        (1, "success", "success", "missed"),
        (1440, "success", "success", "missed"),
        (0, "failure", "skipped", "failure"),
        (0, "success", "skipped", "proof"),
        (0, None, None, "in_progress"),
        (None, None, None, "missing"),
    ],
)
def test_latest_scheduled_observation(endpoint, age, conclusion, proof, error):
    url, responses = endpoint
    runs = []
    if age is not None:
        created = datetime.now(UTC).replace(hour=12, minute=45, second=0, microsecond=0)
        if created > datetime.now(UTC):
            created -= timedelta(days=1)
        runs.append(
            {
                "id": 42,
                "created_at": (created - timedelta(minutes=age)).isoformat(),
                "status": "completed" if conclusion else "in_progress",
                "conclusion": conclusion,
            }
        )
    responses[RUNS] = {"workflow_runs": runs}
    responses[JOBS] = {
        "jobs": [{"steps": [{"name": "Verify hosted archive", "conclusion": proof}]}]
    }
    result = observe("schedule", "team/repo", "--api", url)
    if error:
        assert result.returncode == 1 and error in result.stderr, result
    else:
        assert result.returncode == 0 and "42" in result.stdout, result
