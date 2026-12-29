"""Normalize pinned NBA box scores and matchup records without network access."""

import csv
import io
import math
import re
import tarfile
from collections import defaultdict
from datetime import date
from pathlib import Path

from basketball_core.archive_coverage import archive_coverage

from tools.radar.source_downloads import fetch

__all__ = ["fetch", "load_season", "load_matchups", "coverage"]

TEAMS = dict(
    zip(
        map(str, range(1610612737, 1610612767)),
        (
            "ATL",
            "BOS",
            "CLE",
            "NOP",
            "CHI",
            "DAL",
            "DEN",
            "GSW",
            "HOU",
            "LAC",
            "LAL",
            "MIA",
            "MIL",
            "MIN",
            "BKN",
            "NYK",
            "ORL",
            "IND",
            "PHI",
            "PHX",
            "POR",
            "SAC",
            "SAS",
            "OKC",
            "TOR",
            "UTA",
            "MEM",
            "WAS",
            "DET",
            "CHA",
        ),
        strict=True,
    )
)
STATS = {
    "fga": "fieldGoalsAttempted",
    "fgm": "fieldGoalsMade",
    "fg3a": "threePointersAttempted",
    "fg3m": "threePointersMade",
    "fta": "freeThrowsAttempted",
    "ftm": "freeThrowsMade",
    "oreb": "reboundsOffensive",
    "dreb": "reboundsDefensive",
    "ast": "assists",
    "tov": "turnovers",
    "stl": "steals",
    "blk": "blocks",
    "pf": "foulsPersonal",
}


def _year(season: str) -> int:
    if not re.fullmatch(r"20\d{2}-\d{2}", season):
        raise ValueError(f"Invalid season {season!r}")
    year = int(season[:4])
    if int(season[5:]) != (year + 1) % 100:
        raise ValueError(f"Invalid season {season!r}")
    return year


def _game_id(value: str) -> str:
    if (
        not isinstance(value, str)
        or not value.isascii()
        or not value.isdecimal()
        or not 1 <= len(value) <= 10
    ):
        raise ValueError(f"Invalid NBA game id {value!r}")
    return value.zfill(10)


def _number(value: str, field: str, integer: bool = False) -> float | int:
    try:
        number = float(value)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Invalid {field}: {value!r}") from exc
    if not math.isfinite(number) or number < 0 or (integer and not number.is_integer()):
        raise ValueError(f"Invalid {field}: {value!r}")
    return int(number) if integer else number


def _team(value: str) -> str:
    try:
        return TEAMS[value]
    except KeyError as exc:
        raise ValueError(f"Unknown NBA team id {value!r}") from exc


def _reader(stream, required: set[str], name: str):
    reader = csv.DictReader(stream, strict=True)
    missing = required.difference(reader.fieldnames or [])
    if missing:
        raise ValueError(f"{name} missing columns {sorted(missing)}")
    return reader


def _box(raw: dict, game: dict, team: str, opponent: str, player: bool) -> dict:
    if {team, opponent} != set(game["teams"]):
        raise ValueError(f"Box score teams disagree with game {game['game_id']}")
    row = {k: game[k] for k in ("season", "game_id", "game_date", "phase")}
    person = raw["personId"] if player else team
    if player and (not person.isdecimal() or int(person) <= 0):
        raise ValueError(f"Invalid person id {person!r}")
    row.update(
        entity_type="player" if player else "team",
        entity_id=person,
        team_id=team,
        opponent_team_id=opponent,
        minutes=_number(raw["numMinutes"], "numMinutes"),
        points=_number(raw["points" if player else "teamScore"], "points", True),
    )
    row.update((key, _number(raw[field], field, True)) for key, field in STATS.items())
    if row["fg3m"] > row["fg3a"] or row["fgm"] > row["fga"] or row["ftm"] > row["fta"]:
        raise ValueError(f"Made shots exceed attempts in {row['game_id']}")
    if row["fg3m"] > row["fgm"] or row["fg3a"] > row["fga"]:
        raise ValueError(f"Three pointers exceed field goals in {row['game_id']}")
    if row["points"] != 2 * row["fgm"] + row["fg3m"] + row["ftm"]:
        raise ValueError(f"Points disagree with shots in {row['game_id']}")
    return row


def _normalize_minutes(players: list[dict], duration: float) -> None:
    # The feed mixes decimal minutes and M.SS, sometimes within a season.
    observed = [row["minutes"] for row in players]
    if abs(sum(observed) - duration) <= 0.25 or all(m == int(m) for m in observed):
        return
    decoded = []
    for value in observed:
        seconds = round((value - int(value)) * 100)
        if seconds > 60 or not math.isclose(value * 100, round(value * 100), abs_tol=1e-6):
            return
        decoded.append(int(value) + seconds / 60)
    if abs(sum(decoded) - duration) <= 0.25:
        for row, minutes in zip(players, decoded, strict=True):
            row["minutes"] = minutes


def load_season(directory: Path, season: str) -> list[dict]:
    """Read league-wide final regular-season and playoff boxes for one NBA season."""
    year = _year(season)
    games = {}
    prefixes = {f"002{year % 100:02d}": "regular", f"004{year % 100:02d}": "playoffs"}
    with (directory / "Games.csv").open(encoding="utf-8-sig", newline="") as stream:
        for raw in _reader(
            stream,
            {
                "gameId",
                "gameDate",
                "hometeamId",
                "awayteamId",
                "homeScore",
                "awayScore",
                "winner",
                "gameType",
            },
            "Games.csv",
        ):
            game_id = _game_id(raw["gameId"])
            if game_id[:5] not in prefixes:
                continue
            if not raw["winner"]:
                continue
            home, away = _team(raw["hometeamId"]), _team(raw["awayteamId"])
            if home == away or raw["winner"] not in (raw["hometeamId"], raw["awayteamId"]):
                raise ValueError(f"Invalid teams/winner in {game_id}")
            game_date = raw["gameDate"][:10]
            date.fromisoformat(game_date)
            scores = {
                home: _number(raw["homeScore"], "homeScore", True),
                away: _number(raw["awayScore"], "awayScore", True),
            }
            if game_id in games:
                raise ValueError(f"Duplicate game {game_id}")
            games[game_id] = dict(
                season=season,
                game_id=game_id,
                game_date=game_date,
                phase=prefixes[game_id[:5]],
                teams=(home, away),
                scores=scores,
            )
    if not games:
        raise ValueError(f"No final NBA games for {season}")
    if any(g["phase"] == "playoffs" for g in games.values()):
        regular_games = sum(g["phase"] == "regular" for g in games.values())
        if regular_games != 1230:
            raise ValueError(f"Incomplete regular season {season}: {regular_games}/1230 games")
    rows = []
    seen = set()
    team_rows = defaultdict(dict)
    appearances = defaultdict(list)
    missing_clocks = defaultdict(set)
    unavailable_players = defaultdict(set)
    for player, filename in ((False, "TeamStatistics.csv"), (True, "PlayerStatistics.csv")):
        team_field, opponent_field = (
            ("playerteamId", "opponentteamId") if player else ("teamId", "opponentTeamId")
        )
        required = {
            "gameId",
            team_field,
            opponent_field,
            "numMinutes",
            "personId" if player else "teamScore",
            *STATS.values(),
        }
        if player:
            required.add("points")
        with (directory / filename).open(encoding="utf-8-sig", newline="") as stream:
            for raw in _reader(stream, required, filename):
                game_id = _game_id(raw["gameId"])
                if game_id not in games:
                    continue
                if (
                    not player
                    and raw[team_field] == raw[opponent_field] == "0"
                    and not raw["numMinutes"]
                ):
                    continue
                if not player and _number(raw["numMinutes"] or "0", "numMinutes") < 240:
                    periods = [raw.get(f"q{i}Points") for i in range(1, 5)]
                    if (
                        not all(periods)
                        or raw.get("ot1Points")
                        or sum(int(q) for q in periods if q) != int(raw["teamScore"])
                    ):
                        raise ValueError(f"Unverified team duration in {game_id}")
                    if not raw["numMinutes"]:
                        missing_clocks[game_id].add(_team(raw[team_field]))
                    raw["numMinutes"] = "240"
                if player and not raw["numMinutes"]:
                    if any(
                        raw[field] not in ("", "0", "0.0") for field in ("points", *STATS.values())
                    ):
                        if missing_clocks[game_id] != set(games[game_id]["teams"]):
                            raise ValueError(f"Player statistics without minutes in {game_id}")
                        unavailable_players[game_id].add(_team(raw[team_field]))
                    continue
                if player and _number(raw["numMinutes"], "numMinutes") == 0:
                    continue
                row = _box(
                    raw, games[game_id], _team(raw[team_field]), _team(raw[opponent_field]), player
                )
                key = (game_id, row["entity_type"], row["entity_id"])
                if key in seen:
                    raise ValueError(f"Duplicate box score {key}")
                seen.add(key)
                if player:
                    appearances[game_id, row["team_id"]].append(row)
                else:
                    if (
                        row["points"] != games[game_id]["scores"][row["team_id"]]
                        or row["minutes"] <= 0
                    ):
                        raise ValueError(f"Team box disagrees with final game {game_id}")
                    team_rows[game_id][row["team_id"]] = row
                rows.append(row)
    for game_id, game in games.items():
        expected = set(game["teams"])
        if set(team_rows[game_id]) != expected:
            raise ValueError(f"Incomplete box scores for {game_id}")
        for team in expected:
            players = appearances[game_id, team]
            if not players and unavailable_players[game_id] != expected:
                raise ValueError(f"Incomplete box scores for {game_id}")
            _normalize_minutes(players, team_rows[game_id][team]["minutes"])
    return sorted(
        rows, key=lambda r: (r["game_date"], r["game_id"], r["entity_type"], r["entity_id"])
    )


def load_matchups(directory: Path, season: str, rows: list[dict]) -> list[dict]:
    """Keep source person direction unchanged; do not infer offensive/defensive roles."""
    year = _year(season)
    games = {r["game_id"] for r in rows if r["team_id"] == "NYK"}
    if not games:
        return []
    match_fields = {
        "points": "player_points",
        "fga": "matchup_field_goals_attempted",
        "fgm": "matchup_field_goals_made",
        "fg3a": "matchup_three_pointers_attempted",
        "fg3m": "matchup_three_pointers_made",
        "ast": "matchup_assists",
        "tov": "matchup_turnovers",
    }
    required = {
        "game_id",
        "team_id",
        "person_id",
        "matchups_person_id",
        "matchup_minutes_sort",
        "partial_possessions",
        *match_fields.values(),
    }
    result = []
    seen = set()
    regular_path = directory / f"matchups_{year}.tar.xz"
    playoff_path = directory / f"matchups_po_{year}.tar.xz"
    if not regular_path.exists() and not playoff_path.exists():
        return []
    has_playoffs = any(r.get("phase") == "playoffs" and r["game_id"] in games for r in rows)
    for suffix in ("", "_po"):
        path = directory / f"matchups{suffix}_{year}.tar.xz"
        if suffix == "_po" and not has_playoffs and not path.exists():
            continue
        with tarfile.open(path, "r:xz") as archive:
            members = [m for m in archive.getmembers() if m.isfile() and m.name.endswith(".csv")]
            if len(members) != 1:
                raise ValueError(f"{path.name} must contain exactly one CSV")
            binary = archive.extractfile(members[0])
            if binary is None:
                raise ValueError("Missing matchup data")
            with io.TextIOWrapper(binary, encoding="utf-8-sig", newline="") as stream:
                for raw in _reader(stream, required, path.name):
                    game_id = _game_id(raw["game_id"])
                    if game_id not in games:
                        continue
                    person, matchup = raw["person_id"], raw["matchups_person_id"]
                    if not all(p.isdecimal() and int(p) > 0 for p in (person, matchup)):
                        raise ValueError(f"Invalid matchup person ids in {game_id}")
                    key = (game_id, person, matchup)
                    if key in seen:
                        raise ValueError(f"Duplicate matchup {key}")
                    seen.add(key)
                    row: dict = dict(
                        season=season,
                        game_id=game_id,
                        team_id=_team(raw["team_id"]),
                        person_id=person,
                        matchup_person_id=matchup,
                        seconds=_number(raw["matchup_minutes_sort"], "matchup_minutes_sort"),
                        partial_possessions=_number(
                            raw["partial_possessions"], "partial_possessions"
                        ),
                    )
                    row.update(
                        (key, _number(raw[field], field, True))
                        for key, field in match_fields.items()
                    )
                    if (
                        row["fgm"] > row["fga"]
                        or row["fg3m"] > row["fg3a"]
                        or row["fg3m"] > row["fgm"]
                    ):
                        raise ValueError(f"Invalid matchup shots in {game_id}")
                    result.append(row)
    if games and not result:
        raise ValueError(f"No NYK matchup coverage for {season}")
    return sorted(
        result, key=lambda r: (r["game_id"], r["team_id"], r["person_id"], r["matchup_person_id"])
    )


def coverage(directory: Path, season: str, rows: list[dict], matchups: list[dict]) -> dict:
    """Expose unavailable tracking and source zero-minute stints without imputing data."""
    _year(season)
    team_rows = [r for r in rows if r["entity_type"] == "team"]
    games = {r["game_id"] for r in team_rows}
    nyk_dates = {r["game_id"]: r["game_date"] for r in team_rows if r["team_id"] == "NYK"}
    nyk_games = nyk_dates.keys()
    matchup_games = {r["game_id"] for r in matchups}
    sums = defaultdict(int)
    for row in rows:
        if row["entity_type"] == "player":
            sums[row["game_id"], row["team_id"]] += row["points"]
    zero_rows = zero_with_stats = excluded_points = missing_minutes = 0
    affected = set()
    with (directory / "PlayerStatistics.csv").open(encoding="utf-8-sig", newline="") as stream:
        required = {"gameId", "numMinutes", "points", *STATS.values()}
        for raw in _reader(stream, required, "PlayerStatistics.csv"):
            game_id = _game_id(raw["gameId"])
            if game_id not in games:
                continue
            if not raw["numMinutes"]:
                missing_minutes += 1
            elif _number(raw["numMinutes"], "numMinutes") == 0:
                zero_rows += 1
                if any(_number(raw[field], field, True) for field in ("points", *STATS.values())):
                    zero_with_stats += 1
                    excluded_points += _number(raw["points"], "points", True)
                    affected.add(game_id)
    return dict(
        season=season,
        rows=len(rows),
        player_rows=sum(r["entity_type"] == "player" for r in rows),
        team_rows=len(team_rows),
        teams=len({r["entity_id"] for r in team_rows}),
        regular_games=len({r["game_id"] for r in team_rows if r["phase"] == "regular"}),
        playoff_games=len({r["game_id"] for r in team_rows if r["phase"] == "playoffs"}),
        matchup_rows=len(matchups),
        nyk_games=len(nyk_games),
        archive=archive_coverage(season, max(nyk_dates.values(), default=None), nyk_games),
        matchup_games=len(matchup_games),
        missing_matchup_games=sorted(nyk_games - matchup_games),
        dates=[min(r["game_date"] for r in rows), max(r["game_date"] for r in rows)]
        if rows
        else [],
        excluded_missing_minutes_rows=missing_minutes,
        missing_player_games=sorted(
            games - {r["game_id"] for r in rows if r["entity_type"] == "player"}
        ),
        excluded_zero_minutes_rows=zero_rows,
        excluded_zero_minutes_with_stats=zero_with_stats,
        excluded_zero_minutes_points=excluded_points,
        excluded_zero_minutes_stat_games=sorted(affected),
        player_team_score_gaps=[
            dict(
                game_id=r["game_id"],
                team_id=r["team_id"],
                team_points=r["points"],
                included_player_points=sums[r["game_id"], r["team_id"]],
            )
            for r in team_rows
            if r["points"] != sums[r["game_id"], r["team_id"]]
        ],
    )
