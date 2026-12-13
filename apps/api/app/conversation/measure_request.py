"""Resolve measures independently of players and game populations."""

from __future__ import annotations

import re
from typing import Literal

from app.services.query_operations import (
    RequestedAggregation,
    normalize_text,
    requested_aggregation,
)
from pydantic import BaseModel, ConfigDict

Mode = Literal["average", "total", "percentage", "made", "attempted"]
Axis = Literal["phase", "venue", "outcome", "opponent"]


class Measure(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    mode: Mode


class MeasureSet(BaseModel):
    measures: tuple[Measure, ...]
    axes: tuple[Axis, ...] = ()
    opponents: tuple[str, ...] = ()


COUNTS = {
    "points": r"points?|pts|ppg|scoring|scor(?:e|ed) (?=more\b)",
    "points_allowed": r"points? allowed|points? conceded|(?:allow(?:ed)?|conceded) points?",
    "margin": r"(?:scoring |point )?margin|point differential",
    "rebounds": r"rebounds?|boards?|rpg|rebounding",
    "offensive_rebounds": r"offensive (?:rebounds?|boards?)|o(?:reb|rbs?)",
    "defensive_rebounds": r"defensive (?:rebounds?|boards?)|d(?:reb|rbs?)",
    "assists": r"assists?|apg|dimes?",
    "turnovers": r"turnovers?|tov",
    "steals": r"steals?|spg",
    "blocks": r"blocks?|bpg",
    "minutes": r"minutes?|mpg|playing time",
    "plus_minus": r"plus minus",
    "games": (
        r"(?:games?|appearances?) (?:played|he played|they played)"
        r"|(?:number of |how many )(?:appearances|games (?:did (?:he|they) play|were played))"
        r"|appearance counts?"
    ),
    "record": r"(?:win loss )?records?",
}
SHOTS = {
    "three_pointers": (
        r"(?:three|3) point(?:er)?s?|threes|from (?:three|deep)|3p[am]",
        "three-pointers",
    ),
    "field_goals": (r"field goals?|fg[am]", "field goals"),
    "free_throws": (r"free throws?|(?:at|from) the (?:free throw )?line|ft[am]", "free throws"),
}
_PATTERNS = {**COUNTS, **{name: pattern for name, (pattern, _) in SHOTS.items()}}
_TOKENS = re.compile(
    r"\b(?:"
    + "|".join(f"(?P<{name}>{pattern})" for name, pattern in reversed(_PATTERNS.items()))
    + r")\b"
)
_AVERAGE = re.compile(
    r"\b(?:averag(?:e[sd]?|ing)|avg|mean|per (?:games?|appearances?)|[parmsb]pg)\b"
)
_PERCENTAGE = re.compile(r"\b(?:percent(?:ages?)?|pct|accuracy|shoot(?:ing)?|shot|better from)\b")
_MAKES = re.compile(r"\b(?:ma(?:ke[sd]?|king|de)|hit|[3f]pm|fgm|ftm)\b")
_ATTEMPTS = re.compile(r"\b(?:attempt(?:ed|s)?|took|take|3pa|fga|fta)\b")
_SEGMENT = re.compile(r"[,;]|\band\b", re.I)
_REFERENCES = re.compile(
    r"\b(?:those|these|same|both|them|their|his|he|him|each|"
    r"that (?:player|total|average|also))\b"
    r"|^(?:and|now|what about|how about)\b"
)
_CLEAR = re.compile(r"\b(?:separately|instead|different player|switch topics?)\b")
_UNSUPPORTED = re.compile(
    r"\b(?:true shooting|effective field goal|assist to turnover ratio|attempt share|"
    r"per (?:100|possession)|pace adjusted|league average|usage rate|player tracking|"
    r"shooting splits|double doubles?|triple doubles?|droughts?|bench|starters?|on court|"
    r"off court|garbage time|shots? at the rim|final score|playoffs? series|"
    r"today|this year|tonight|opinion|why|should|would|what if)\b"
)


def refers(q: str) -> bool:
    return bool(_REFERENCES.search(q) and not _CLEAR.search(q))


def supported(q: str) -> bool:
    return not _UNSUPPORTED.search(q)


def mode_for(q: str) -> RequestedAggregation | None:
    if _AVERAGE.search(q):
        return "average"
    return requested_aggregation(q)


def shot_details(q: str) -> bool:
    return bool(_MAKES.search(q) or _ATTEMPTS.search(q))


def measures_in(question: str) -> tuple[Measure, ...]:
    question = re.sub(
        r"\b(offensive|defensive)\s+and\s+(offensive|defensive)\s+(boards?|rebounds?)\b",
        r"\1 \3 and \2 \3",
        question,
        flags=re.IGNORECASE,
    )
    normalized = normalize_text(question.replace("%", " percentage "))
    default = mode_for(normalized) or "total"
    percentage = bool(_PERCENTAGE.search(normalized))
    makes, attempts = bool(_MAKES.search(normalized)), bool(_ATTEMPTS.search(normalized))
    found: dict[Measure, None] = {}
    for clause in _SEGMENT.split(question.replace("%", " percentage ")):
        q = normalize_text(clause)
        mode = mode_for(q) or default
        for match in _TOKENS.finditer(q):
            key = match.lastgroup
            assert key is not None
            if key in SHOTS:
                if (
                    percentage
                    or makes
                    and attempts
                    or "from " in match[0]
                    or "the line" in match[0]
                ):
                    found[Measure(key=key, mode="percentage")] = None
                elif attempts:
                    found[Measure(key=key, mode="attempted")] = None
                elif makes or mode == "total":
                    found[Measure(key=key, mode="made")] = None
                else:
                    found[Measure(key=f"{key}_made", mode=mode)] = None
            else:
                chosen = "total" if key in {"games", "record"} else mode
                found[Measure(key=key, mode=chosen)] = None
    return tuple(found)


def switch_mode(measures: tuple[Measure, ...], mode: Mode | None) -> tuple[Measure, ...]:
    if mode not in {"average", "total"}:
        return measures
    return tuple(
        dict.fromkeys(
            Measure(key=m.key, mode=mode)
            if m.mode in {"average", "total"} and m.key not in {"games", "record"}
            else m
            for m in measures
        )
    )
