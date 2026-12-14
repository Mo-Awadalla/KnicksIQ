"""Keep only final Knicks games from the pinned NBA action archives."""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import logging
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
_LOG = logging.getLogger(__name__)


def _whole(value: object) -> int:
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    raise ValueError(f"Expected a nonnegative integer, got {value!r}")


def _cached(path: Path, day: str, scores: dict[str, int]) -> list[dict]:
    data = json.loads(path.read_text())
    if data["scores"] != scores or data["date"] != day:
        raise ValueError("Cached game no longer matches the league box scores")
    plays = data["events"]
    if not isinstance(plays, list) or not plays:
        raise ValueError("Cached game has no plays")
    final = [_whole(plays[-1]["scoreHome"]), _whole(plays[-1]["scoreAway"])]
    if (teams := data.get("teams")) is not None:
        if (
            not isinstance(teams, dict)
            or set(teams) != {"home", "away"}
            or set(teams.values()) != scores.keys()
            or final != [scores[teams[side]] for side in ("home", "away")]
        ):
            raise ValueError("Cached plays disagree with the final home and away scores")
    elif sorted(final) != sorted(scores.values()):
        raise ValueError("Cached plays disagree with the final score")
    return plays


def _live(path: Path, day: str, scores: dict[str, int]) -> list[dict]:
    board = httpx.get(f"{_ESPN}/scoreboard", params={"dates": day.replace("-", "")}, timeout=20)
    board.raise_for_status()
    for event in board.json()["events"]:
        if not event["status"]["type"]["completed"]:
            continue
        teams = event["competitions"][0]["competitors"]
        codes = {r["id"]: r["team"]["abbreviation"] for r in teams}
        codes = {k: _ALIASES.get(v, v) for k, v in codes.items()}
        if {codes[r["id"]]: _whole(r["score"]) for r in teams} != scores:
            continue
        response = httpx.get(f"{_ESPN}/summary", params={"event": event["id"]}, timeout=20)
        response.raise_for_status()
        plays = response.json().get("plays")
        if not plays:
            return []
        final = {codes[r["id"]]: _whole(plays[-1][r["homeAway"] + "Score"]) for r in teams}
        if final != scores:
            # A corrected final can disagree with the event stream. Never rewrite the plays.
            return []
        actions = [
            dict(
                actionNumber=p["sequenceNumber"],
                teamTricode=codes.get(p.get("team", {}).get("id")),
                period=_whole(p["period"]["number"]),
                clock=p["clock"]["displayValue"],
                description=p.get("text"),
                actionType=p["type"]["text"],
                scoreHome=_whole(p["homeScore"]),
                scoreAway=_whole(p["awayScore"]),
            )
            for p in plays
        ]
        tmp = path.with_suffix(".partial")
        tmp.write_text(
            json.dumps(
                dict(
                    date=day,
                    scores=scores,
                    events=actions,
                    espn_id=event["id"],
                    teams={row["homeAway"]: codes[row["id"]] for row in teams},
                )
            )
        )
        tmp.replace(path)
        return actions
    return []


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

    def play_row(
        game_id: str, event: dict[str, Any], number: int, nba_player_id: str
    ) -> tuple[Any, ...]:
        if not isinstance(event, dict):
            raise ValueError("Play is not an object")
        team = event.get("teamTricode") or None
        clock, action, description = event["clock"], event["actionType"], event.get("description")
        if (
            not isinstance(clock, str)
            or not isinstance(action, str)
            or (description is not None and not isinstance(description, str))
        ):
            raise ValueError(f"Invalid play text in Knicks game {game_id}")
        if team not in {None, "NYK", games[game_id]}:
            raise ValueError(f"Foreign team in Knicks game {game_id}")
        return (
            season,
            game_id,
            number,
            _whole(event["period"]),
            clock,
            team,
            nba_player_id,
            action,
            description or "",
            _whole(event["scoreHome"]),
            _whole(event["scoreAway"]),
        )

    def espn_rows(game_id: str, plays: list[dict]) -> list[tuple]:
        # ESPN appends corrections with new sequence numbers but inserts
        # the revised plays in chronological order in the array.
        return [play_row(game_id, play, i, "0") for i, play in enumerate(plays, start=1)]

    def record(game_id: str, event: dict[str, Any]) -> None:
        number = _whole(event["actionNumber"])
        row = play_row(game_id, event, number, str(event.get("personId") or "0"))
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
    cache_paths = {game_id: directory / f"espn-{game_id}.json" for game_id in missing}
    cached_games = {game_id for game_id, path in cache_paths.items() if path.is_file()}
    if live or cached_games:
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
            path = cache_paths[game_id]

            normalized = []
            if game_id in cached_games:
                try:
                    normalized = espn_rows(game_id, _cached(path, box["game_date"], scores))
                except (KeyError, TypeError, ValueError) as exc:
                    _LOG.warning("Unusable ESPN cache for %s: %s", game_id, exc)
            if not normalized and live:
                try:
                    normalized = espn_rows(game_id, _live(path, box["game_date"], scores))
                except (KeyError, TypeError, ValueError) as exc:
                    _LOG.warning("Unusable live ESPN plays for %s: %s", game_id, exc)
            for row in normalized:
                events[game_id, row[2]] = row
            if normalized:
                seen.add(game_id)
    unavailable = sorted(games.keys() - seen)
    if not seen or (unavailable and not (live or cached_games)):
        raise ValueError(f"Missing Knicks play-by-play for {unavailable}")
    if unavailable:
        _LOG.warning("No verified Knicks play-by-play for %s", ", ".join(unavailable))
    return [events[key] for key in sorted(events)]
