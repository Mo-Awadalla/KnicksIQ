"""Compare one nightly build to the hosted archive, or check the last scheduled proof."""

import argparse
import json
import os
import re
from datetime import UTC, date, datetime, timedelta
from http.client import HTTPException
from pathlib import Path
from urllib.request import Request, urlopen

GITHUB = "https://api.github.com"


def _get(url: str) -> dict:
    # Cloudflare refuses urllib's default client name with a 403.
    headers = {"Cache-Control": "no-cache", "User-Agent": "KnicksIQ-Nightly-Check/1.0"}
    request = Request(url, headers=headers)
    if url.startswith(GITHUB + "/repos/") and (token := os.getenv("GITHUB_TOKEN")):
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urlopen(request, timeout=15) as response:
        return json.load(response)


def _archive(root: Path, api: str) -> None:
    seasons = [entry for entry in root.iterdir() if entry.is_dir()]
    if len(seasons) != 1:
        raise ValueError("expected exactly one season of publication evidence")
    directory = seasons[0]
    source = json.loads((directory / "coverage.json").read_text())["archive"]
    report = json.loads((directory / "report.json").read_text())
    if source["season"] != directory.name or report["season"] != directory.name:
        raise ValueError("season mismatch in publication evidence")
    games, through = source["games"], source["through"]
    if type(games) is not int or games < 0 or games != report["knicks_games"]:
        raise ValueError("invalid or inconsistent Knicks games count")
    if (not games and through is not None) or (
        games
        and (not isinstance(through, str) or date.fromisoformat(through).isoformat() != through)
    ):
        raise ValueError("invalid archive through date")
    if not re.fullmatch("[0-9a-f]{64}", source["game_ids_sha256"]):
        raise ValueError("invalid game_ids_sha256")
    version, plays = report["archive_version"], report["verified_play_games"]
    if not isinstance(version, str) or not version.strip():
        raise ValueError("missing archive_version")
    if type(plays) is not int or not 0 <= plays <= games:
        raise ValueError("invalid verified_play_games")

    live = _get(f"{api}/health/ready")
    if live["status"] != "ready":
        raise ValueError("API unavailable; freshness unknown")
    if not isinstance(live.get("archive"), dict):
        raise ValueError("hosted archive evidence unavailable; freshness unknown")
    actual = {**live["archive"], "data_version": live["data_version"]}
    expected = {**source, "data_version": version, "play_by_play_games": plays}
    differences = [
        f"{key}: expected {value!r}, hosted {actual.get(key)!r}"
        for key, value in expected.items()
        if key not in actual or type(actual[key]) is not type(value) or actual[key] != value
    ]
    if differences:
        raise ValueError("archive mismatch: " + "; ".join(differences))
    print(f"Matched {directory.name} through {through}, plays {plays}/{games}, version {version}")


def _schedule(repo: str, api: str) -> None:
    actions = f"{api}/repos/{repo}/actions"
    scheduled = f"{actions}/workflows/stat-radar.yml/runs?event=schedule&branch=main&per_page=1"
    runs = _get(scheduled)["workflow_runs"]
    if not runs:
        raise ValueError("missing scheduled stat-radar run")
    run = runs[0]
    run_id = run["id"]
    created = datetime.fromisoformat(run["created_at"])
    now = datetime.now(UTC)
    due = now.replace(hour=12, minute=45, second=0, microsecond=0)
    if now < due:
        due -= timedelta(days=1)
    if not due <= created <= now:
        raise ValueError(f"missed scheduled observation at {due}; latest: {created}")
    if run["status"] != "completed" or run["conclusion"] != "success":
        raise ValueError(f"run {run_id}: {run['status']} / {run['conclusion']}")
    # GitHub can report success even when the entire publisher job was skipped.
    jobs = _get(f"{actions}/runs/{run_id}/jobs")["jobs"]
    if not any(
        step["name"] == "Verify hosted archive" and step["conclusion"] == "success"
        for job in jobs
        for step in job.get("steps", [])
    ):
        raise ValueError(f"run {run_id}: missing successful hosted archive proof")
    print(f"Scheduled run {run_id} ({created}) verified the hosted archive")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    archive = commands.add_parser("archive")
    archive.add_argument("build", type=Path)
    archive.add_argument("--api", default="https://api.knicksiq.win")
    schedule = commands.add_parser("schedule")
    schedule.add_argument("repo")
    schedule.add_argument("--api", default=GITHUB)
    args = parser.parse_args()
    try:
        if args.command == "archive":
            _archive(args.build, args.api)
        else:
            _schedule(args.repo, args.api)
    except (OSError, HTTPException, ValueError, TypeError, KeyError) as exc:
        raise SystemExit(f"Freshness not verified: {exc}") from exc


if __name__ == "__main__":
    main()
