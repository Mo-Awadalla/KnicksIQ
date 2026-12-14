"""Stage normalized, scoreboard-verified play-by-play in the archive transaction."""

from __future__ import annotations

import logging
import re
import unicodedata
from collections import defaultdict
from decimal import Decimal

import asyncpg

_LOG = logging.getLogger(__name__)
_CLOCK = re.compile(r"(?:(\d{1,2}):)?(\d{1,2}(?:\.\d{1,3})?)")
_NBA_CLOCK = re.compile(r"PT(\d{1,2})M(\d{1,2}(?:\.\d{1,3})?)S")
_DISTANCE = re.compile(r"\b(\d{1,3})[- ]foot\b", re.IGNORECASE)
_BLOCKED_SHOOTER = re.compile(r"\bblocks (.+?)\s*['’]s ", re.IGNORECASE)
_ACTOR_BOUNDARY = re.compile(
    r"\s+(?:makes|misses|enters the game for|(?:offensive |defensive )?rebound|"
    r"bad pass|lost ball|out of bounds|steps out|traveling|(?:\d+ second|palming|back court|"
    r"double dribble|kicked ball|discontinue dribble) turnover|(?:[\w-]+ )?foul|"
    r"offensive charge|defensive 3-seconds|offensive goaltending)\b",
    re.IGNORECASE,
)
_EVENT_COLUMNS = (
    "game_id",
    "sequence",
    "period",
    "clock",
    "team_id",
    "player_id",
    "event_type",
    "description",
    "home_score",
    "away_score",
    "score_margin",
    "shot_type",
    "shot_result",
    "shot_distance_ft",
)
_SIMPLE = {
    "substitution": "substitution",
    "rebound": "rebound",
    "offensive rebound": "rebound",
    "defensive rebound": "rebound",
    "timeout": "timeout",
    "full timeout": "timeout",
    "jumpball": "jump_ball",
    "jump ball": "jump_ball",
    "jump_ball": "jump_ball",
    "end period": "period_end",
    "period_end": "period_end",
    "period_start": "period_start",
    "start period": "period_start",
    "traveling": "turnover",
    "offensive charge": "foul",
    "delay technical": "foul",
    "defensive 3-seconds technical": "foul",
    "flopping technical": "foul",
}
# These source records have no representation in GameEvent. Score-bearing
# records are never dropped just because the archive has no enum for them.
_ADMINISTRATIVE = {
    "block",
    "steal",
    "ejection",
    "violation",
    "challenge",
    "defensive goaltending",
    "kicked ball",
    "delay of game",
    "end game",
    "game",
}


class _UnverifiedPlays(ValueError):
    pass


def _clock(raw: str, period: int) -> tuple[Decimal, str]:
    match = _NBA_CLOCK.fullmatch(raw) or _CLOCK.fullmatch(raw)
    if not match:
        raise _UnverifiedPlays(f"invalid clock {raw!r}")
    minutes, seconds = match.groups()
    remaining = 60 * int(minutes or 0) + Decimal(seconds)
    if (minutes is not None and Decimal(seconds) >= 60) or remaining > (
        720 if period <= 4 else 300
    ):
        raise _UnverifiedPlays(f"clock outside period: {raw!r}")
    whole, fraction = divmod(remaining, 1)
    minutes, seconds = divmod(int(whole), 60)
    display = f"{minutes}:{seconds:02}" + (
        format(fraction.normalize(), "f")[1:] if fraction else ""
    )
    return remaining, display


def _name(text: str) -> str:
    return " ".join(
        "".join(
            c
            for c in unicodedata.normalize("NFKD", text.casefold())
            if not unicodedata.combining(c)
        )
        .replace("’", "'")
        .split()
    )


def _actor(description: str) -> str | None:
    if match := _BLOCKED_SHOOTER.search(description):
        return _name(match[1])
    if match := _ACTOR_BOUNDARY.search(description):
        return _name(description[: match.start()])
    return None


def _kind(raw: str, description: str, points: int) -> tuple[str, str | None, str | None]:
    label = " ".join(raw.lower().split())
    text = description.lower()
    if label in _SIMPLE:
        return _SIMPLE[label], None, None
    if label == "period":
        if text == "period start":
            return "period_start", None, None
        if text == "period end":
            return "period_end", None, None
    if "turnover" in label:
        return "turnover", None, None
    if "foul" in label:
        return "foul", None, None
    if label in _ADMINISTRATIVE or label.startswith(("coach's challenge", "ref-initiated review")):
        return "unsupported", None, None

    free_throw = label in {"freethrow", "free_throw"} or label.startswith("free throw")
    if not (
        free_throw
        or label in {"2pt", "3pt", "heave", "made_shot", "missed_shot"}
        or any(token in label for token in ("shot", "layup", "dunk", "hook"))
    ):
        raise _UnverifiedPlays(f"unrecognized play type {raw!r}")
    if (
        " misses " in text
        or text.startswith("miss ")
        or " blocks " in text
        or label == "missed_shot"
    ):
        result = "missed"
    elif " makes " in text or label == "made_shot":
        result = "made"
    elif label in {"2pt", "3pt", "heave", "freethrow", "free_throw"}:
        result = "made" if points else "missed"
    else:
        raise _UnverifiedPlays(f"no shot result for {description!r}")
    if free_throw:
        return "free_throw", "ft", result
    if label == "3pt" or re.search(r"\b(?:3[- ]?pt|three[- ]point)\b", text):
        shot_type = "3pt"
    elif label == "2pt" or re.search(r"\b(?:2[- ]?pt|two[- ]point)\b", text):
        shot_type = "2pt"
    elif result == "made" and points in (2, 3):
        shot_type = f"{points}pt"
    else:
        shot_type = "unknown"
    return f"{result}_shot", shot_type, result


def _verified(
    game: asyncpg.Record,
    plays: list[tuple],
    players: dict[int, int],
    roster: dict[tuple[int, str, str], int | None],
    roster_teams: dict[tuple[int, int], str],
) -> tuple[list[tuple], dict[int, tuple[int, int]]]:
    game_id, home_team, away_team = game["id"], game["home_team_id"], game["away_team_id"]
    final = game["home_score"], game["away_score"]
    if final[0] == final[1]:
        raise _UnverifiedPlays("final is tied")
    if not plays:
        raise _UnverifiedPlays("no plays")
    periods: dict[int, tuple[int, int]] = {}
    events: list[tuple] = []
    score = opening_score = (0, 0)
    last_period, last_sequence, last_clock = 1, 0, Decimal(720)
    for season, _, sequence, period, raw_clock, team, person, kind, text, home, away in plays:
        if (
            season != game["season"]
            or team not in {None, home_team, away_team}
            or sequence <= last_sequence
            or period > 14
        ):
            raise _UnverifiedPlays("invalid season, team, sequence or period")
        last_sequence = sequence
        if period != last_period:
            if period != last_period + 1 or last_period not in periods:
                raise _UnverifiedPlays("missing or unclosed period")
            if period > 4 and score[0] != score[1]:
                raise _UnverifiedPlays("overtime begins with an untied score")
            last_period, opening_score = period, score
            last_clock = Decimal(720 if period <= 4 else 300)
        clock, display = _clock(raw_clock, period)
        if clock > last_clock:
            raise _UnverifiedPlays(f"clock moved backwards at action {sequence}")
        last_clock = clock
        delta = home - score[0], away - score[1]
        scored = sum(delta)
        event, shot_type, result = _kind(kind, text, scored)
        if result == "made":
            expected = {"ft": 1, "2pt": 2, "3pt": 3}.get(shot_type or "")
            if (
                scored != expected
                or (team == home_team and delta != (scored, 0))
                or (team == away_team and delta != (0, scored))
                or team is None
            ):
                raise _UnverifiedPlays(f"inconsistent scoring play at action {sequence}")
        elif delta != (0, 0):
            raise _UnverifiedPlays(f"unattributed score change at action {sequence}")
        score = home, away
        if len(text) > 512:
            raise _UnverifiedPlays(f"description exceeds archive limit at action {sequence}")
        if event == "unsupported":
            continue
        if period in periods:
            raise _UnverifiedPlays(f"play after end of period {period}")
        if event == "period_end":
            if clock != 0:
                raise _UnverifiedPlays(f"period {period} closes before the clock expires")
            periods[period] = home - opening_score[0], away - opening_score[1]
        player = None
        if person not in (None, "", "0", 0):
            try:
                player = players.get(int(person))
            except (TypeError, ValueError) as exc:
                raise _UnverifiedPlays(f"invalid NBA player ID at action {sequence}") from exc
            if (
                player
                and (game_id, player) in roster_teams
                and roster_teams[game_id, player] != team
            ):
                player = None
        elif team and (actor := _actor(text)):
            player = roster.get((game_id, team, actor))
        distance = _DISTANCE.search(text) if shot_type is not None else None
        events.append(
            (
                game_id,
                sequence,
                period,
                display,
                team,
                player,
                event,
                text,
                home,
                away,
                home - away,
                shot_type,
                result,
                int(distance[1]) if distance else None,
            )
        )
    if score != final or len(periods) != last_period or last_period < 4:
        raise _UnverifiedPlays("plays do not close all periods at the independent final score")
    return events, periods


async def stage_events(
    db: asyncpg.Connection,
    release_id: int,
    game_ids: dict[str, int],
    players: dict[int, int],
    events: list[tuple],
) -> None:
    """Write verified plays and period scores for newly staged Knicks games only."""
    if not db.is_in_transaction():
        raise ValueError("Event staging requires the caller's archive transaction")
    games = await db.fetch(
        """SELECT g.id,g.nba_game_id,g.season,g.home_team_id,g.away_team_id,
                  g.home_score,g.away_score
           FROM public.games g JOIN public.dataset_releases r ON r.id=g.release_id
           WHERE g.release_id=$1 AND g.id=ANY($2::int[]) AND r.status='staged'
             AND g.status='final' AND g.data_status='summary_only'
             AND 'NYK' IN (g.home_team_id,g.away_team_id)""",
        release_id,
        list(game_ids.values()),
    )
    matched = {
        game["nba_game_id"]: game
        for game in games
        if game_ids.get(game["nba_game_id"]) == game["id"]
    }
    by_game: dict[str, list[tuple]] = defaultdict(list)
    for row in events:
        if row[1] in matched:
            by_game[row[1]].append(row)
    roster: dict[tuple[int, str, str], int | None] = {}
    roster_teams: dict[tuple[int, int], str] = {}
    if by_game:
        participants = await db.fetch(
            """SELECT s.game_id,s.team_id,s.player_id,p.full_name
               FROM public.player_game_stats s JOIN public.players p ON p.id=s.player_id
               WHERE s.release_id=$1 AND s.game_id=ANY($2::int[])""",
            release_id,
            [matched[nba_id]["id"] for nba_id in by_game],
        )
        for row in participants:
            key = row["game_id"], row["team_id"], _name(row["full_name"])
            roster[key] = None if key in roster else row["player_id"]
            roster_teams[row["game_id"], row["player_id"]] = row["team_id"]
    event_rows: list[tuple] = []
    period_rows: list[tuple] = []
    ready: list[int] = []
    for nba_id, game in matched.items():
        try:
            normalized, periods = _verified(
                game, by_game.get(nba_id, []), players, roster, roster_teams
            )
        except _UnverifiedPlays as exc:
            _LOG.warning("Game %s remains summary-only: %s", nba_id, exc)
            continue
        event_rows.extend(normalized)
        for period, (home, away) in periods.items():
            period_rows.append((release_id, game["id"], game["home_team_id"], period, home))
            period_rows.append((release_id, game["id"], game["away_team_id"], period, away))
        ready.append(game["id"])
    if ready:
        await db.copy_records_to_table(
            "game_events", schema_name="public", records=event_rows, columns=_EVENT_COLUMNS
        )
        await db.copy_records_to_table(
            "period_scores",
            schema_name="public",
            records=period_rows,
            columns=("release_id", "game_id", "team_id", "period", "points"),
        )
        await db.execute(
            "UPDATE public.games SET data_status='events_ready' "
            "WHERE release_id=$1 AND id=ANY($2::int[])",
            release_id,
            ready,
        )
