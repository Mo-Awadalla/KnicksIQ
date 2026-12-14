"""Keep only final Knicks games from the pinned NBA action archives."""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import tarfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import httpx


def _actions(path: Path) -> Iterable[dict[str, Any]]:
    with tarfile.open(path, "r:xz") as tar:
        for member in tar:
            if not member.isfile() or not member.name.endswith(".csv"):
                continue
            stream = tar.extractfile(member)
            if stream is None:
                raise ValueError("Missing action data")
            with io.TextIOWrapper(stream, encoding="utf-8-sig") as file:
                yield from csv.DictReader(file)


_ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
_ALIASES = {"NY": "NYK", "GS": "GSW", "NO": "NOP", "SA": "SAS", "WSH": "WAS", "UTAH": "UTA"}


def _live(directory: Path, game_id: str, day: str, scores: dict[str, int]) -> list[dict]:
    path = directory / f"espn-{game_id}.json"
    if path.is_file():
        data = json.loads(path.read_text())
        if data["scores"] != scores or data["date"] != day:
            raise ValueError("Cached game no longer matches the league box scores")
        return data["events"]
    board = httpx.get(f"{_ESPN}/scoreboard", params={"dates": day.replace("-", "")}, timeout=20)
    board.raise_for_status()
    for event in board.json()["events"]:
        if not event["status"]["type"]["completed"]:
            continue
        teams = event["competitions"][0]["competitors"]
        codes = {r["id"]: r["team"]["abbreviation"] for r in teams}
        codes = {k: _ALIASES.get(v, v) for k, v in codes.items()}
        if {codes[r["id"]]: int(r["score"]) for r in teams} != scores:
            continue
        response = httpx.get(f"{_ESPN}/summary", params={"event": event["id"]}, timeout=20)
        response.raise_for_status()
        plays = response.json()["plays"]
        final = {codes[r["id"]]: plays[-1][r["homeAway"] + "Score"] for r in teams}
        if final != scores:
            # A corrected final can disagree with the event stream. Never rewrite the plays.
            return []
        actions = [
            dict(
                actionNumber=p["sequenceNumber"],
                teamTricode=codes.get(p.get("team", {}).get("id")),
                period=p["period"]["number"],
                clock=p["clock"]["displayValue"],
                description=p.get("text"),
                actionType=p["type"]["text"],
                scoreHome=p["homeScore"],
                scoreAway=p["awayScore"],
            )
            for p in plays
        ]
        tmp = path.with_suffix(".partial")
        tmp.write_text(
            json.dumps(dict(date=day, scores=scores, events=actions, espn_id=event["id"]))
        )
        tmp.replace(path)
        return actions
    raise ValueError(f"No final play-by-play matches {game_id} on {day}")


def knicks_events(
    directory: Path,
    season: str,
    rows: list[dict[str, Any]],
    *,
    live: bool = False,
    bundle: Path | None = None,
    sha256: str | None = None,
) -> list[tuple[Any, ...]]:
    games = {
        r["game_id"]: r["opponent_team_id"]
        for r in rows
        if r["entity_type"] == "team" and r["team_id"] == "NYK"
    }
    events: dict[tuple[str, int], tuple[Any, ...]] = {}
    seen: set[str] = set()

    def record(game_id: str, event: dict[str, Any]) -> None:
        number = int(event["actionNumber"])
        team = event.get("teamTricode") or None
        if team not in {None, "NYK", games[game_id]}:
            raise ValueError(f"Foreign team in Knicks game {game_id}")
        row = (
            season,
            game_id,
            number,
            int(event["period"]),
            event["clock"],
            team,
            str(event.get("personId") or "0"),
            event["actionType"],
            event.get("description") or "",
            int(event["scoreHome"]),
            int(event["scoreAway"]),
        )
        if events.setdefault((game_id, number), row) != row:
            raise ValueError(f"Conflicting action {game_id}/{number}")
        seen.add(game_id)

    if bundle:
        if hashlib.sha256(bundle.read_bytes()).hexdigest() != sha256:
            raise ValueError("Knicks release checksum mismatch")
        with gzip.open(bundle) as source:
            release = json.load(source)
        if release["manifest"]["season"] == season:
            for row in release["data"]["events"]:
                game_id = row["nba_game_id"]
                if game_id not in games:
                    raise ValueError("Knicks archive and season calendar disagree")
                record(
                    game_id,
                    dict(
                        actionNumber=row["sequence"],
                        clock=row["clock"],
                        period=row["period"],
                        teamTricode=row["team_id"],
                        personId=row["nba_player_id"],
                        actionType=row["event_type"],
                        description=row["description"],
                        scoreHome=row["home_score"],
                        scoreAway=row["away_score"],
                    ),
                )
    covered = seen.copy()
    for suffix in ("", "_po"):
        if len(seen) == len(games):
            break
        path = directory / f"cdnnba{suffix}_{season[:4]}.tar.xz"
        if not path.exists():
            continue
        for event in _actions(path):
            game_id = event["gameId"].zfill(10)
            if game_id in games and game_id not in covered:
                record(game_id, event)
    missing = sorted(games.keys() - seen)
    if live and missing:
        boxes = {
            r["game_id"]: r for r in rows if r["entity_type"] == "team" and r["team_id"] == "NYK"
        }
        opponents = {
            r["game_id"]: r["points"]
            for r in rows
            if r["entity_type"] == "team" and r["opponent_team_id"] == "NYK"
        }
        for game_id in missing:
            box = boxes[game_id]
            scores = {"NYK": box["points"], games[game_id]: opponents[game_id]}
            for event in _live(directory, game_id, box["game_date"], scores):
                record(game_id, event)
    if not seen or (not live and games.keys() - seen):
        raise ValueError(f"Missing Knicks play-by-play for {sorted(games.keys() - seen)}")
    return [events[key] for key in sorted(events)]
