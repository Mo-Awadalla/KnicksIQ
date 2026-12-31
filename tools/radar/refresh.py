"""Build a season from pinned public box scores. Publication is explicit and offline by default."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
from basketball_core import MODERN_REGULAR_GAMES

from tools.radar.events import knicks_events
from tools.radar.publish import encode, publish
from tools.radar.source import coverage, fetch, load_season

REVISION = "46488f0f8e1cab58fc1256511ea808166a443a15"
DATASET = "https://www.kaggle.com/api/v1/datasets/view/eoinamoore/historical-nba-data-and-player-box-scores"


def _hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build(args: argparse.Namespace, season: str, version: int) -> dict[str, Any]:
    rows = load_season(args.source, season)
    year = int(season[:4]) + 1
    regular = [r for r in rows if r["phase"] == "regular" and r["entity_type"] == "team"]
    if len({r["team_id"] for r in regular}) != 30:
        raise ValueError("Cannot publish a partial league")
    if date.today() >= date(year, 5, 1) or any(r["phase"] == "playoffs" for r in rows):
        if set(Counter(r["team_id"] for r in regular).values()) != {MODERN_REGULAR_GAMES}:
            raise ValueError(
                f"Completed modern seasons require {MODERN_REGULAR_GAMES} regular games per team"
            )
    events = knicks_events(
        args.source, season, rows, live=args.fetch, bundle=args.bundle, sha256=args.sha256
    )
    nyk = {r["game_id"] for r in rows if r["team_id"] == "NYK"}
    metadata = {
        "kaggle_version": version,
        "nba_data_revision": args.revision,
        "missing_pbp_games": sorted(nyk - {event[1] for event in events}),
        "source_hashes": {
            name: _hash(args.source / name)
            for name in ("Games.csv", "TeamStatistics.csv", "PlayerStatistics.csv")
        },
    }
    directory = args.out / season
    directory.mkdir(exist_ok=True, parents=True)
    (directory / "coverage.json").write_text(encode(coverage(args.source, season, rows)) + "\n")
    report = dict(metadata, season=season, rows=len(rows))
    if args.publish:
        report = asyncio.run(
            publish(season, rows, events, metadata, remote=args.remote, source=args.source)
        )
    (directory / "report.json").write_text(encode(report) + "\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--season", action="append")
    parser.add_argument("--version", type=int, default=572)
    parser.add_argument("--revision", default=REVISION)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--sha256")
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--nightly", action="store_true")
    parser.add_argument(
        "--publish",
        action="store_true",
        help="Publish completed Knicks games and plays to the chat archive.",
    )
    parser.add_argument("--remote", action="store_true")
    args = parser.parse_args()
    if args.publish and not (args.nightly or len(args.season or []) == 1):
        parser.error("--publish requires --nightly or exactly one season")
    if args.remote and not (args.publish and args.nightly):
        parser.error("Remote publication requires --publish --nightly")
    if bool(args.bundle) != bool(args.sha256):
        parser.error("Supply both the reviewed bundle and its SHA256")
    if args.nightly:
        if not args.fetch or args.season:
            parser.error("Nightly refresh selects its own season and requires --fetch")
        today = datetime.now(UTC).date()
        year = today.year if today.month >= 10 else today.year - 1
        args.season = [f"{year}-{(year + 1) % 100:02d}"]
        response = httpx.get(DATASET, timeout=30, follow_redirects=True)
        response.raise_for_status()
        args.version = int(response.json()["currentVersionNumber"])
        token = os.environ.get("RADAR_GITHUB_TOKEN")
        source = httpx.get(
            "https://api.github.com/repos/shufinskiy/nba_data/commits/main",
            headers={"Authorization": f"Bearer {token}"} if token else {},
            timeout=30,
        )
        source.raise_for_status()
        args.revision = source.json()["sha"]
    if not args.season or not 1 <= len(set(args.season)) == len(args.season) <= 5:
        parser.error("Select one to five distinct seasons")
    if args.fetch:
        fetch(args.source, args.season, args.version, args.revision)
    for season in args.season:
        print(encode(build(args, season, args.version)), flush=True)


if __name__ == "__main__":
    main()
