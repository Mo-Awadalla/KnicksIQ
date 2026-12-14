"""Season filters are query choices, not extra values in the games table."""

from __future__ import annotations

import re
from datetime import date
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from app.models.game import Game

SeasonFilter = Literal["regular", "play_in", "playoffs", "combined"]
PlayoffRound = Literal["first_round", "conference_semifinals", "conference_finals", "nba_finals"]
_ROUNDS: dict[PlayoffRound, str] = {
    "first_round": "first round",
    "conference_semifinals": "conference semifinals",
    "conference_finals": "conference finals",
    "nba_finals": "NBA Finals",
}
PHASE_LABELS = {
    "regular": "regular season",
    "play_in": "play-in",
    "playoffs": "playoffs",
    "combined": "regular season and playoffs combined",
}
_REGULAR = re.compile(r"\bregular season\b")
_PLAYOFFS = re.compile(r"\b(?:playoffs?|post ?season)\b")
_COMBINED = re.compile(
    r"\b(?:including|include|includes|counting|plus) (?:the )?(?:playoffs?|post ?season)\b"
    r"|\b(?:combine|combining) (?:the )?regular season and (?:the )?(?:playoffs?|post ?season)\b"
    r"|\b(?:all (?:season )?phases|(?:whole|entire|full) archive|both phases combined)\b"
    r"|\b(?:combine|combining|count) (?:them |the )?both\b|\bboth combined\b"
)
_RESET = re.compile(r"\b(?:this|that|the whole|the full|the entire|whole|entire|full) season\b")
_GAME = re.compile(
    r"\b(?:that game|same game|the game|last game|latest game|most recent game|game where|"
    r"overtime game|in that one|that night|that stretch|that possession|play by play|"
    r"actual play|one play|recap|report|what happened|tell the story|walk me through)\b"
    r"|\b(?:the|those) (?:\d+|two|three|four|five|six|seven|eight|nine|ten) (?:knicks )?games\b"
    r"|\bgame (?:vs|versus|against|at)\b|\bscored \d+\b"
)
_PHASE_ONLY = re.compile(
    r"(?:(?:and|what about|how about|now|only|just|in|the|for|his|during|include|including|"
    r"combine|count|both|all|across|plus|with|those|them|together) )*"
    r"(?:regular season|playoffs?|post ?season|play in|both|all phases|this season|whole season|"
    r"(?:(?:nba|(?:eastern )?conference) )?(?:semi)?finals|(?:first|second) round|ecf)"
    r"(?: (?:games?|appearances?|and|the|regular season|playoffs?|post ?season|together|"
    r"combined|only|now|again))*"
)


def phase_only(q: str) -> bool:
    return bool(_PHASE_ONLY.fullmatch(q))


def resets_season(q: str) -> bool:
    return bool(_RESET.search(q))


def explicit_phase(q: str) -> SeasonFilter | None:
    playoff = _PLAYOFFS.search(q)
    if (
        _COMBINED.search(q)
        or (playoff and re.search(r"\b(?:combined|combine|together|plus)\b", q))
        or re.search(r"\bwith (?:the )?(?:playoffs?|post ?season)\b", q)
        or (phase_only(q) and q.endswith("both"))
    ):
        return "combined"
    if _REGULAR.search(q):
        return "combined" if playoff else "regular"
    if playoff:
        return "playoffs"
    if re.search(r"\bplay in (?:tournament|games?|round)\b|\bthe play in$", q):
        return "play_in"
    if resets_season(q):
        return "regular"
    return None


def separate_phases(q: str) -> bool:
    return bool(
        _REGULAR.search(q)
        and _PLAYOFFS.search(q)
        and not _COMBINED.search(q)
        and not re.search(r"\b(?:combined|combine|together|plus)\b", q)
    )


def playoff_round(q: str) -> PlayoffRound | None:
    if re.search(r"\b(?:conference finals?|ecf)\b", q):
        return "conference_finals"
    if re.search(r"\bfinals\b", q):
        return "nba_finals"
    if re.search(r"\b(?:conference )?semifinals?\b|\bsecond round\b", q):
        return "conference_semifinals"
    if re.search(r"\bfirst round\b", q):
        return "first_round"
    return None


def round_label(round_name: PlayoffRound) -> str:
    return _ROUNDS[round_name]


def round_dates(
    name: PlayoffRound, games: list[Game], start: date | None, end: date | None
) -> tuple[date, date] | None:
    # The source omits series labels. Its playoff IDs encode season, round, series and game.
    number = {
        "first_round": 1,
        "conference_semifinals": 2,
        "conference_finals": 3,
        "nba_finals": 4,
    }[name]
    pattern = re.compile(rf"004\d{{2}}00{number}\d[1-7]")
    days = [
        g.game_date
        for g in games
        if g.season_type == "playoffs"
        and g.source_name == "NbaApiDataSource"
        and pattern.fullmatch(g.nba_game_id)
        and (not start or g.game_date >= start)
        and (not end or g.game_date <= end)
    ]
    return (days[0], days[-1]) if days else None


def season_filter(
    q: str, *, calendar: bool, previous: SeasonFilter | None = None
) -> SeasonFilter | None:
    if playoff_round(q):
        return "playoffs"
    if phase := explicit_phase(q):
        return phase
    if calendar or _GAME.search(q):
        return None
    return previous or "regular"


def phase_values(phase: SeasonFilter | None) -> list[object]:
    if phase == "combined":
        return ["regular", "playoffs"]
    return [phase] if phase else []


def admits_phase(phase: SeasonFilter | None, actual: str) -> bool:
    if phase == "combined":
        return actual in {"regular", "playoffs"}
    return phase is None or actual == phase
