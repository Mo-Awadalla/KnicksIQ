"""Published games as plain rows, from the Knicks' side, with one meaning per field.

Rows of a published release never change, so each release is built once and shared.
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date
from typing import Any

from app.services.player_identity import known_target, mentions, normalize_text
from app.services.team_aliases import TEAM_ALIASES
from app.stats.expressions import PlanError, Row, parse
from app.stats.plan import Phase

KNICKS = "NYK"
# Public name -> stored column. Shared by player and team box scores.
BOX = {
    "points": "points",
    "rebounds": "rebounds",
    "oreb": "offensive_rebounds",
    "dreb": "defensive_rebounds",
    "assists": "assists",
    "steals": "steals",
    "blocks": "blocks",
    "turnovers": "turnovers",
    "fouls": "personal_fouls",
    "fgm": "field_goals_made",
    "fga": "field_goals_attempted",
    "threes": "three_pointers_made",
    "threes_att": "three_pointers_attempted",
    "ftm": "free_throws_made",
    "fta": "free_throws_attempted",
}
GAME = (
    "season phase date month weekday game_no games_ago opponent conference division home won "
    "team_points opp_points margin overtimes after_all_star rest_days prev_won round series_game"
).split()
_QUARTERS = [f"{side}q{n}" for side in ("", "opp_") for n in range(1, 5)]
_LEADS = ["lead_q1", "lead_half", "lead_q3"]
_FLOW = ["ot", "opp_ot", "largest_lead", "largest_deficit", "lead_changes", "run", "opp_run"]
_PLAY = (
    "team player quarter clock kind made three distance points assist oreb text us them "
    "lead_before lead clutch at_rim"
).split()
_DOUBLES = ("points", "rebounds", "assists", "steals", "blocks")
FIELDS: dict[str, frozenset[str]] = {
    "team_games": frozenset(
        [*GAME, *BOX, *(f"opp_{key}" for key in BOX), *_QUARTERS, *_LEADS, *_FLOW]
        + ["bench", "opp_bench"]
    ),
    "player_games": frozenset(
        [*GAME, *BOX, *(f"team_{key}" for key in BOX), *(f"opp_{key}" for key in BOX)]
        + ["player", "team", "starter", "minutes", "plus_minus"]
        + ["double_double", "triple_double"]
    ),
    "plays": frozenset([*GAME, *_PLAY]),
    "league_games": frozenset(
        [*BOX, *(f"opp_{key}" for key in BOX)]
        + ["season", "phase", "date", "month", "team", "opponent", "won", "margin"]
    ),
}
# The same on every row of one game.
SHARED = {
    "team_games": frozenset(),
    "player_games": FIELDS["player_games"]
    & {*GAME, *(f"{side}_{key}" for side in ("team", "opp") for key in BOX)},
    "plays": frozenset(GAME),
    "league_games": frozenset(),
}
CLUTCH_SECONDS, CLUTCH_MARGIN = 300, 5
ARC_FEET = 23
RIM_FEET = 4
_RIM = re.compile(r"layup|dunk|\btip\b|putback|finger roll|alley", re.I)
_ASSIST = re.compile(r"\(([^()]+?) (?:\d+ AST|assists?)\)")
_MISS = re.compile(r"^MISS\b|\bmisses\b|\bblocks\b")
_PLAYOFF_ID = re.compile(r"004\d\d00(\d)\d(\d)$")


def _near(distance: float | None, text: str) -> bool:
    """One feed leaves the distance off most layups and dunks, so the words count too."""
    return bool(_RIM.search(text)) or (distance is not None and distance <= RIM_FEET)


def seconds(clock: str | None) -> float | None:
    try:
        minutes, _, rest = (clock or "").rpartition(":")
        return int(minutes or 0) * 60 + float(rest)
    except ValueError:
        return None


def _box(row: Any, prefix: str = "") -> dict[str, Any]:
    return {prefix + key: getattr(row, column) for key, column in BOX.items()}


def _all_star(days: Sequence[date]) -> date | None:
    """The first game after the long mid-February gap, once it has been played."""
    february = [day for day in days if day.month == 2]
    gaps = [(b - a, b) for a, b in zip(february, february[1:], strict=False) if (b - a).days >= 5]
    return max(gaps)[1] if gaps else None


def game_rows(season: str, games: Sequence[Any], teams: Mapping[str, Any]) -> dict[int, dict]:
    """What is true of a game no matter whose stats are being counted."""
    result: dict[int, dict] = {}
    regular = [game.game_date for game in games if game.season_type == "regular"]
    restart = _all_star(regular)
    for phase in ("regular", "playoffs"):
        played = [game for game in games if game.season_type == phase]
        previous = None
        for number, game in enumerate(played, 1):
            home = game.home_team_id == KNICKS
            opponent = game.away_team_id if home else game.home_team_id
            ours, theirs = (
                (game.home_score, game.away_score) if home else (game.away_score, game.home_score)
            )
            team = teams.get(opponent)
            series = _PLAYOFF_ID.search(game.nba_game_id) if phase == "playoffs" else None
            result[game.id] = {
                "season": season,
                "phase": phase,
                "date": game.game_date.isoformat(),
                "month": game.game_date.isoformat()[:7],
                "weekday": game.game_date.strftime("%A"),
                "game_no": number,
                "games_ago": len(played) - number + 1,
                "opponent": opponent,
                "conference": team.conference if team else None,
                "division": team.division if team else None,
                "home": home,
                "won": ours > theirs,
                "team_points": ours,
                "opp_points": theirs,
                "margin": ours - theirs,
                "overtimes": None,
                "after_all_star": game.game_date >= restart if restart else False,
                "rest_days": (game.game_date - previous[0]).days - 1 if previous else None,
                "prev_won": previous[1] if previous else None,
                "round": int(series[1]) if series else None,
                "series_game": int(series[2]) if series else None,
            }
            previous = game.game_date, ours > theirs
    return result


def play_rows(
    game: Mapping[str, Any], events: Sequence[Any], names: Mapping[int, str], roster: Sequence[Any]
) -> list[dict[str, Any]]:
    """Both feeds in one shape. Scores carry forward because one feed zeroes them."""
    rows, us, them, shooter = [], 0, 0, None
    # The feeds credit "Porter Jr." or "Kevin Porter Jr.".
    credited = {
        (team, normalize_text(said)): name
        for team, name in roster
        for said in (name, name.partition(" ")[2])
    }
    for event in events:
        text = " ".join((event.description or "").split())
        kind = str(getattr(event.event_type, "value", event.event_type))
        before = us - them
        home, away = event.home_score or 0, event.away_score or 0
        if home + away > us + them:
            us, them = (home, away) if game["home"] else (away, home)
        scored = abs((us - them) - before)
        shot = kind in {"made_shot", "missed_shot"}
        if kind == "missed_shot" and not _MISS.search(text):
            kind, shot = "violation", False
        made = None
        if shot or kind == "free_throw":
            made = not _MISS.search(text)
            kind = "shot" if shot else kind
        three = None
        if shot:
            three = "3PT" in text or "three point" in text or scored == 3
            three = three or str(getattr(event.shot_type, "value", event.shot_type)) == "3pt"
            # The newer feed leaves the value off some misses. Its distances still show the arc.
            if made is False and not text.startswith("MISS"):
                three = three or (event.shot_distance_ft or 0) >= ARC_FEET
        offensive = event.team_id == shooter if kind == "rebound" and event.team_id else None
        if made is False:
            shooter = event.team_id
        assist = None
        if shot and made and (match := _ASSIST.search(text)):
            assist = credited.get((event.team_id, normalize_text(match[1])), match[1])
        clock = seconds(event.clock)
        rows.append(
            {
                **game,
                "team": event.team_id,
                "player": names.get(event.player_id),
                "quarter": event.period,
                "clock": clock,
                "kind": kind,
                "made": made,
                "three": three,
                "distance": event.shot_distance_ft,
                "at_rim": _near(event.shot_distance_ft, text) if kind == "shot" else None,
                "points": scored if made else 0,
                "assist": assist,
                "oreb": offensive,
                "text": text,
                "us": us,
                "them": them,
                "lead_before": before,
                "lead": us - them,
                "clutch": event.period >= 4
                and clock is not None
                and clock <= CLUTCH_SECONDS
                and abs(before) <= CLUTCH_MARGIN,
            }
        )
    return rows


def flow(plays: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """How the lead moved. Only games with a full play feed have this."""
    leads = [play["lead"] for play in plays]
    changes, holder = 0, 0
    for lead in leads:
        side = (lead > 0) - (lead < 0)
        if side and holder and side != holder:
            changes += 1
        holder = side or holder
    best = {True: 0, False: 0}
    streak, ours = 0, None
    for play in plays:
        if not (points := play["lead"] - play["lead_before"]):
            continue
        if (points > 0) is not ours:
            streak, ours = 0, points > 0
        streak += abs(points)
        best[points > 0] = max(best[points > 0], streak)
    return {
        "largest_lead": max(0, *leads),
        "largest_deficit": max(0, *(-lead for lead in leads)),
        "lead_changes": changes,
        "run": best[True],
        "opp_run": best[False],
    }


class SeasonRows:
    """Every row of one published season."""

    def __init__(self, season: str, tables: Mapping[str, Sequence[Any]], teams: Mapping[str, Any]):
        self.season = season
        games = tables["games"]
        about = game_rows(season, games, teams)
        names = {player.id: player.full_name for player in tables["players"]}
        periods: dict[int, dict[str, int]] = defaultdict(dict)
        played: dict[int, set[int]] = defaultdict(lambda: {4})
        for row in tables["periods"]:
            played[row.game_id].add(row.period)
            prefix = "" if row.team_id == KNICKS else "opp_"
            name = f"{prefix}q{row.period}" if row.period <= 4 else f"{prefix}ot"
            periods[row.game_id][name] = periods[row.game_id].get(name, 0) + row.points
        boxes = {(row.game_id, row.team_id == KNICKS): row for row in tables["team_boxes"]}
        # A player's own team is team_, the team he faced is opp_.
        sides = {
            (game.id, ours): {**_box(boxes[game.id, ours], "team_")}
            | _box(boxes[game.id, not ours], "opp_")
            for game in games
            for ours in (True, False)
            if (game.id, True) in boxes and (game.id, False) in boxes
        }
        self.player_games: list[dict[str, Any]] = []
        roster: dict[int, list[tuple[str, str]]] = defaultdict(list)
        bench: dict[int, dict[str, int]] = defaultdict(lambda: {"bench": 0, "opp_bench": 0})
        for row in tables["player_boxes"]:
            name = names[row.player_id]
            roster[row.game_id].append((row.team_id, name))
            # Zero minutes means he did not play.
            if not row.minutes:
                continue
            box = _box(row)
            tens = sum(box[key] >= 10 for key in _DOUBLES)
            if not row.starter:
                key = "bench" if row.team_id == KNICKS else "opp_bench"
                bench[row.game_id][key] += row.points
            self.player_games.append(
                {
                    **about[row.game_id],
                    **sides.get((row.game_id, row.team_id == KNICKS), {}),
                    **box,
                    "player": name,
                    "team": row.team_id,
                    "starter": bool(row.starter),
                    "minutes": row.minutes,
                    "plus_minus": row.plus_minus,
                    "double_double": tens >= 2,
                    "triple_double": tens >= 3,
                }
            )
        events: dict[int, list[Any]] = defaultdict(list)
        for event in tables["events"]:
            events[event.game_id].append(event)
        self.plays: list[dict[str, Any]] = []
        flows: dict[int, dict[str, int]] = {}
        self.without_plays = dict.fromkeys(("regular", "playoffs"), 0)
        for game in games:
            info = about[game.id]
            if scores := periods.get(game.id):
                info["overtimes"] = max(p for p in played[game.id]) - 4
                scores.setdefault("ot", 0)
                scores.setdefault("opp_ot", 0)
                lead = 0
                for n, name in enumerate(_LEADS, 1):
                    lead += scores[f"q{n}"] - scores[f"opp_q{n}"]
                    scores[name] = lead
            if not events[game.id]:
                self.without_plays[info["phase"]] += 1
                continue
            plays = play_rows(info, events[game.id], names, roster[game.id])
            info["overtimes"] = max(0, plays[-1]["quarter"] - 4)
            self.plays.extend(plays)
            flows[game.id] = flow(plays)
        for rows in (self.player_games, self.plays):
            starts = {info["date"]: info["overtimes"] for info in about.values()}
            for row in rows:
                row["overtimes"] = starts[row["date"]]
        blank = dict.fromkeys([*_QUARTERS, *_LEADS, *_FLOW])
        self.team_games = [
            {
                **blank,
                **about[game.id],
                **_box(boxes[game.id, True]),
                **_box(boxes[game.id, False], "opp_"),
                **periods.get(game.id, {}),
                **flows.get(game.id, {}),
                **bench[game.id],
            }
            for game in games
            if (game.id, True) in boxes and (game.id, False) in boxes
        ]
        self.league_games = [dict(row) for row in tables["league"]]

    def span(self) -> str:
        """What this season's rows cover, so nobody mistakes them for live news."""
        if not self.team_games:
            return f"The {self.season} data has no finished games yet."
        last = self.team_games[-1]
        return (
            f"The {self.season} data has {len(self.team_games)} games. The latest is "
            f"{last['date']} against {last['opponent']}. Nothing after that is known."
        )

    def players(self, side: str) -> set[str]:
        return {
            row["player"]
            for row in self.player_games
            if side == "all" or (row["team"] == KNICKS) is (side == KNICKS)
        }


class Archive:
    def __init__(self, seasons: Mapping[str, SeasonRows], current: str):
        self.seasons = seasons
        self.current = current

    def fields(self, source: str) -> frozenset[str]:
        return FIELDS[source]

    def _season(self, season: str) -> SeasonRows:
        if season not in self.seasons:
            raise PlanError(f"No {season} archive. Seasons: {', '.join(sorted(self.seasons))}")
        return self.seasons[season]

    def rows(self, source: str, season: str, phase: Phase, side: str) -> Sequence[Row]:
        rows: Sequence[Row] = getattr(self._season(season), source)
        if source in {"player_games", "plays"} and side != "all":
            if side not in {KNICKS, "opponents"}:
                raise PlanError("side must be NYK, opponents or all")
            rows = [row for row in rows if (row["team"] == KNICKS) is (side == KNICKS)]
        if source == "league_games" and not rows:
            raise PlanError(f"No league-wide games for {season}")
        return rows if phase == "combined" else [row for row in rows if row["phase"] == phase]

    def opposing(self, conditions: Sequence[str], seasons: Sequence[str]) -> bool:
        """Asking about a team, or a player who isn't a Knick, means both sides' rows."""
        chosen = [self._season(season) for season in seasons]
        knicks = {name for season in chosen for name in season.players(KNICKS)}
        others = sorted({name for season in chosen for name in season.players("all")} - knicks)
        for condition in conditions:
            tree = parse(condition)
            names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
            if "team" in names:
                return True
            said = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)]
            for value in said if "player" in names else ():
                known = [*mentions(sorted(knicks), str(value))]
                if not known and any(True for _ in mentions(others, str(value))):
                    return True
        return False

    def shared(self, source: str) -> frozenset[str]:
        return SHARED[source]

    def missing(self, source: str, season: str, phase: Phase) -> str | None:
        if source != "plays":
            return None
        gaps = self._season(season).without_plays
        count = sum(gaps.values()) if phase == "combined" else gaps[phase]
        return f"{count} {season} games have no play-by-play" if count else None

    def resolver(self, seasons: Iterable[str], side: str) -> Callable[[str, str], str]:
        chosen = [self._season(season) for season in seasons] or list(self.seasons.values())
        everyone = sorted(
            {name for season in self.seasons.values() for name in season.players("all")}
        )

        def resolve(field: str, value: str) -> str:
            if not value:
                return value
            if field in {"player", "assist"}:
                return self._player(value, chosen, side, everyone)
            if field in {"opponent", "team"}:
                return self._team(value)
            return value

        return resolve

    @staticmethod
    def _team(value: str) -> str:
        code = value.upper()
        if code == KNICKS or code in TEAM_ALIASES.values():
            return code
        if value.lower() in {"knicks", "new york", "new york knicks"}:
            return KNICKS
        words = normalize_text(value).split()
        for size in range(len(words), 0, -1):
            for start in range(len(words) - size + 1):
                if found := TEAM_ALIASES.get(" ".join(words[start : start + size])):
                    return found
        raise PlanError(f"No NBA team called {value}")

    @staticmethod
    def _player(value: str, seasons: list[SeasonRows], side: str, everyone: list[str]) -> str:
        """Prefer the players these rows can contain, then anyone the archive knows."""
        pools = [sorted({n for s in seasons for n in s.players(side)}), everyone]
        for pool in pools:
            if value in pool:
                return value
            found = [mention.choices for mention in mentions(pool, value)]
            if len(found) == 1 and len(found[0]) == 1 and found[0][0] in everyone:
                return found[0][0]
            if found and len(found[0]) > 1:
                raise PlanError(f"{value} could be {' or '.join(found[0])}; use the full name")
        if name := known_target(value):
            raise PlanError(f"{name} has no games in this archive")
        raise PlanError(f"No player called {value} in this archive")
