"""Reconcile final Knicks games and appearances before staging the public archive."""

import csv
from collections import defaultdict
from datetime import date, datetime
from math import isclose
from pathlib import Path
from typing import NamedTuple
from zoneinfo import ZoneInfo

from tools.radar.source import (
    STATS,
    TEAMS,
    _box,
    _game_id,
    _normalize_minutes,
    _number,
    _reader,
    _year,
)

_COUNT_COLUMNS = {
    "points": "points",
    "fgm": "field_goals_made",
    "fga": "field_goals_attempted",
    "fg3m": "three_pointers_made",
    "fg3a": "three_pointers_attempted",
    "ftm": "free_throws_made",
    "fta": "free_throws_attempted",
    "oreb": "offensive_rebounds",
    "dreb": "defensive_rebounds",
    "ast": "assists",
    "stl": "steals",
    "blk": "blocks",
    "tov": "turnovers",
    "pf": "personal_fouls",
}
STAT_COLUMNS = (*_COUNT_COLUMNS.values(), "rebounds", "plus_minus")


class Game(NamedTuple):
    nba_id: str
    day: str
    phase: str
    home: str
    away: str
    home_score: int
    away_score: int


class TeamBox(NamedTuple):
    team: str
    counts: tuple[int, ...]


class Appearance(NamedTuple):
    nba_id: int
    name: str
    team: str
    position: str | None
    minutes: float
    counts: tuple[int, ...]


class GameBox(NamedTuple):
    game: Game
    teams: tuple[TeamBox, ...]
    players: list[Appearance]


def _final_games(source: Path, season: str) -> dict[str, Game]:
    year = _year(season)
    phases = {f"002{year % 100:02d}": "regular", f"004{year % 100:02d}": "playoffs"}
    today = datetime.now(ZoneInfo("America/New_York")).date()
    games = {}
    name = "Games.csv"
    with (source / name).open(encoding="utf-8-sig", newline="") as stream:
        for raw in _reader(
            stream,
            {"gameId", "gameDate", "hometeamId", "awayteamId", "homeScore", "awayScore", "winner"},
            name,
        ):
            game_id = _game_id(raw["gameId"])
            phase = phases.get(game_id[:5])
            home = TEAMS.get(raw["hometeamId"])
            away = TEAMS.get(raw["awayteamId"])
            if phase is None or not raw["winner"] or "NYK" not in (home, away):
                continue
            try:
                home_score = int(raw["homeScore"])
                away_score = int(raw["awayScore"])
                day = date.fromisoformat(raw["gameDate"][:10])
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Invalid final result in {game_id}") from exc
            winner = raw["hometeamId"] if home_score > away_score else raw["awayteamId"]
            if (
                game_id in games
                or home is None
                or away is None
                or home == away
                or min(home_score, away_score) <= 0
                or home_score == away_score
                or raw["winner"] != winner
                or not date(year, 10, 1) <= day < date(year + 1, 8, 1)
                or day > today
            ):
                raise ValueError(f"Invalid final result in {game_id}")
            games[game_id] = Game(
                game_id, day.isoformat(), phase, home, away, home_score, away_score
            )
    if not games:
        raise ValueError(f"No completed Knicks games for {season}")
    return games


def _rows_by_game(rows: list[dict], games: dict[str, Game], season: str) -> dict[str, dict]:
    result: dict[str, dict] = defaultdict(dict)
    for row in rows:
        game_id = row["game_id"]
        if game_id not in games:
            if "NYK" in (row["team_id"], row["opponent_team_id"]):
                raise ValueError(f"Missing authoritative final result for {game_id}")
            continue
        game = games[game_id]
        kind = row["entity_type"]
        key = kind, row["entity_id"]
        if (
            key in result[game_id]
            or row["season"] != season
            or row["game_date"] != game.day
            or row["phase"] != game.phase
            or {row["team_id"], row["opponent_team_id"]} != {game.home, game.away}
            or kind not in {"player", "team"}
            or (kind == "team" and row["entity_id"] != row["team_id"])
        ):
            raise ValueError(f"Inconsistent normalized box for {game_id}")
        result[game_id][key] = row
    return result


def _player_rows(source: Path, games: dict[str, Game]) -> dict[str, list[dict]]:
    result: dict[str, list[dict]] = defaultdict(list)
    name = "PlayerStatistics.csv"
    required = {
        "gameId",
        "personId",
        "firstName",
        "lastName",
        "gameDate",
        "playerteamId",
        "opponentteamId",
        "home",
        "numMinutes",
        "points",
        "plusMinusPoints",
        "startingPosition",
        *STATS.values(),
    }
    with (source / name).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        columns = next(reader, [])
        if missing := required.difference(columns):
            raise ValueError(f"{name} missing columns {sorted(missing)}")
        game_column = columns.index("gameId")
        for values in reader:
            if values and (game_id := values[game_column].zfill(10)) in games:
                result[game_id].append(dict(zip(columns, values, strict=True)))
    return result


def _counts(row: dict, plus_minus: int) -> tuple[int, ...]:
    return tuple(row[k] for k in _COUNT_COLUMNS) + (row["oreb"] + row["dreb"], plus_minus)


def _appearances(game: Game, raw_rows: list[dict], season: str) -> dict[str, list[dict]]:
    teams: dict[str, list[dict]] = {game.home: [], game.away: []}
    seen = set()
    source_game = dict(
        game_id=game.nba_id, game_date=game.day, phase=game.phase, season=season, teams=tuple(teams)
    )
    for raw in raw_rows:
        person = int(raw["personId"])
        name = " ".join(" ".join((raw["firstName"], raw["lastName"])).split())
        team = TEAMS.get(raw["playerteamId"])
        opponent = TEAMS.get(raw["opponentteamId"])
        position = raw["startingPosition"].strip() or None
        minutes = _number(raw["numMinutes"] or "0", "numMinutes")
        plus_minus = int(raw["plusMinusPoints"] or ("0" if not minutes else ""))
        if (
            team not in teams
            or opponent not in teams
            or team == opponent
            or person in seen
            or not 0 < person <= 2**31 - 1
            or not name
            or len(name) > 128
            or raw["gameDate"][:10] != game.day
            or raw["home"] != ("1" if team == game.home else "0")
            or (position is not None and len(position) > 8)
        ):
            raise ValueError("Invalid player identity, game metadata or starting position")
        seen.add(person)
        if not minutes:
            if (
                position
                or plus_minus
                or any(_number(raw[key] or "0", key, True) for key in ("points", *STATS.values()))
            ):
                raise ValueError("A non-playing player has statistics")
            row: dict = dict.fromkeys(_COUNT_COLUMNS, 0)
            row.update(minutes=0.0)
        else:
            row = _box(raw, source_game, team, opponent, True)
        row.update(person=person, name=name, position=position, plus_minus=plus_minus)
        teams[team].append(row)
    return teams


def _reconcile_team(
    team: str,
    score: int,
    plus_minus: int,
    duration: float,
    team_row: dict,
    raw_players: list[dict],
    normalized: dict,
) -> tuple[TeamBox, list[Appearance]]:
    if duration != team_row["minutes"] or team_row["points"] != score:
        raise ValueError(f"Team box disagrees with {team} final result")
    played = [p for p in raw_players if p["minutes"]]
    _normalize_minutes(played, duration)
    expected = {str(p["person"]) for p in played}
    if normalized.keys() != expected:
        raise ValueError(f"Incomplete {team} player box")
    if (
        sum(p["position"] is not None for p in played) != 5
        or not isclose(sum(p["minutes"] for p in played), duration, abs_tol=0.25)
        or any(p["minutes"] > duration / 5 for p in played)
        or sum(p["plus_minus"] for p in played) != 5 * plus_minus
    ):
        raise ValueError(f"Inconsistent {team} player minutes, starters or plus/minus")
    for key in _COUNT_COLUMNS:
        total = sum(p[key] for p in played)
        # NBA team-only rebounds and turnovers need not be credited to a player.
        if team_row[key] != total and not (
            key in {"oreb", "dreb", "tov"} and team_row[key] > total
        ):
            raise ValueError(f"{team} player totals disagree with team {key}")
    for player in played:
        box = normalized[str(player["person"])]
        if not isclose(player["minutes"], box["minutes"], abs_tol=1e-6) or any(
            player[k] != box[k] for k in _COUNT_COLUMNS
        ):
            raise ValueError(f"Inconsistent {team} normalized player box")
    appearances = [
        Appearance(
            p["person"], p["name"], team, p["position"], p["minutes"], _counts(p, p["plus_minus"])
        )
        for p in raw_players
    ]
    return TeamBox(team, _counts(team_row, plus_minus)), appearances


def archive_boxes(source: Path, season: str, rows: list[dict]) -> list[GameBox]:
    games = _final_games(source, season)
    rows_by_game = _rows_by_game(rows, games, season)
    raw_players = _player_rows(source, games)
    boxes = []
    for game in sorted(games.values(), key=lambda g: (g.day, g.nba_id)):
        game_rows = rows_by_game[game.nba_id]
        try:
            source_players = _appearances(game, raw_players[game.nba_id], season)
            duration = game_rows["team", game.home]["minutes"]
            if duration < 240 or (duration - 240) % 25:
                raise ValueError("Invalid team duration")
            normalized: dict[str, dict] = {game.home: {}, game.away: {}}
            for (kind, entity_id), row in game_rows.items():
                if kind == "player":
                    normalized[row["team_id"]][entity_id] = row
            margin = game.home_score - game.away_score
            teams = []
            players = []
            for team, score, plus_minus in (
                (game.home, game.home_score, margin),
                (game.away, game.away_score, -margin),
            ):
                box, appearances = _reconcile_team(
                    team,
                    score,
                    plus_minus,
                    duration,
                    game_rows["team", team],
                    source_players[team],
                    normalized[team],
                )
                teams.append(box)
                players.extend(appearances)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Invalid player or team box in {game.nba_id}: {exc}") from exc
        boxes.append(GameBox(game, tuple(teams), sorted(players)))
    return boxes
