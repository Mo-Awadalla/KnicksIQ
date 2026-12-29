"""Resolve measures independently of players and game populations."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from app.services.query_operations import (
    RequestedAggregation,
    normalize_text,
    requested_aggregation,
    without_outcome_rates,
)
from app.services.query_resolution import ResolvedQuery
from pydantic import BaseModel, ConfigDict

Mode = Literal[
    "average", "total", "percentage", "made", "attempted", "made_average", "attempted_average"
]
Axis = Literal["phase", "venue", "outcome", "opponent"]


class Measure(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    mode: Mode


class MeasureSet(BaseModel):
    measures: tuple[Measure, ...]
    axes: tuple[Axis, ...] = ()
    opponents: tuple[str, ...] = ()
    low_first: bool = False


COUNTS = {
    "points": r"points?|pts|ppg|scoring|scor(?:e|ed) (?=(?:more|less|fewer)\b)",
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
        r"|(?:number of |how many )(?:appearances|games (?:were played|"
        r"(?:did|has|have) (?:\w+ ){1,4}(?:play|played)))"
        r"|appearance counts?"
    ),
    "record": r"(?:win loss )?records?",
}
SHOTS = {
    "three_pointers": (
        r"(?:three|3) point(?:er)?s?|threes|from (?:three|deep)|3p[am]?",
        "three-pointers",
    ),
    "field_goals": (r"field goals?|from the field|fg[am]?", "field goals"),
    "free_throws": (r"free throws?|(?:at|from) the (?:free throw )?line|ft[am]?", "free throws"),
}
_RATE_WORD = r"(?:percentage|percent|pct|rate)"
_RESULT_RATES = {
    "win_percentage": rf"(?:win(?:s|ning)?|w) {_RATE_WORD}",
    "loss_percentage": rf"(?:loss(?:es)?|losing|l) {_RATE_WORD}",
}
_PATTERNS = {**COUNTS, **{name: pattern for name, (pattern, _) in SHOTS.items()}, **_RESULT_RATES}
_TOKENS = re.compile(
    r"\b(?:"
    + "|".join(f"(?P<{name}>{pattern})" for name, pattern in reversed(_PATTERNS.items()))
    + r")\b"
)
_AVERAGE = re.compile(
    r"\b(?:averag(?:e[sd]?|ing)|avg|mean|per (?:games?|appearances?)|[parmsb]pg)\b"
)
_TOTAL = re.compile(r"\b(?:totals?|altogether|in all|in aggregate)\b")
_PERCENTAGE = re.compile(r"\b(?:percent(?:ages?)?|pct|accuracy)\b")
_SHOOTING = re.compile(r"\b(?:shoot(?:ing)?|shot|better from)\b")
_MAKES = re.compile(r"\b(?:ma(?:ke[sd]?|king|de)|hits?|[3f]pm|fgm|ftm)\b")
_ATTEMPTS = re.compile(r"\b(?:attempt(?:ed|s|ing)?|took|tak(?:e|es|ing)|3pa|fga|fta)\b")
_SEGMENT = re.compile(r"[,;]|\b(?:and|or|plus(?!\s+minus))\b", re.I)
_GAMES_BASIS = re.compile(r"\bper (?:game|appearance)s? played\b")
_FIXED_COUNTS = frozenset({"games", "record"})
_SHOT_TOTAL: dict[Mode, Mode] = {"made_average": "made", "attempted_average": "attempted"}
_SHOT_AVERAGE: dict[Mode, Mode] = {"made": "made_average", "attempted": "attempted_average"}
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


def _explicit_mode(q: str) -> RequestedAggregation | None:
    if _AVERAGE.search(q):
        return "average"
    if _TOTAL.search(q):
        return "total"
    return None


def mode_for(q: str) -> RequestedAggregation | None:
    return _explicit_mode(q) or requested_aggregation(q)


def shot_details(q: str) -> bool:
    return bool(_MAKES.search(q) or _ATTEMPTS.search(q))


@dataclass(frozen=True)
class _Clause:
    text: str
    keys: tuple[str, ...]
    mode: RequestedAggregation | None


def _clauses(question: str) -> tuple[_Clause, ...]:
    question = re.sub(
        r"\b(offensive|defensive)\s+and\s+(offensive|defensive)\s+(boards?|rebounds?)\b",
        r"\1 \3 and \2 \3",
        question,
        flags=re.IGNORECASE,
    )
    clauses = []
    for part in _SEGMENT.split(question.replace("%", " percentage ")):
        q = normalize_text(part)
        if not q:
            continue
        q = _GAMES_BASIS.sub("per game", q)
        # A percentage-point difference is a unit of change, not a scoring request.
        q = re.sub(r"\b(?:percentage|percent|pct) points?\b", "", q)
        matches = list(_TOKENS.finditer(q))
        keys = tuple(
            match.lastgroup
            for match in matches
            if match.lastgroup is not None
            and not (
                match[0] == "record"
                and len(matches) > 1
                and re.search(r"\b(?:did|does|do|to)\b", q[: match.start()])
            )
        )
        clauses.append(_Clause(without_outcome_rates(q), keys, _explicit_mode(q)))
    return tuple(clauses)


def _nearby(positions: list[int], position: int) -> int | None:
    return min(positions, key=lambda i: abs(i - position)) if positions else None


def _shot_modes(q: str, *, implicit_percentage: bool = False) -> tuple[Mode, ...]:
    modes: list[Mode] = []
    if _MAKES.search(q):
        modes.append("made")
    if _ATTEMPTS.search(q):
        modes.append("attempted")
    if _PERCENTAGE.search(q) or (
        implicit_percentage
        and not modes
        and (_SHOOTING.search(q) or re.search(r"\b(?:from (?:three|deep|the field)|the line)\b", q))
    ):
        modes.append("percentage")
    return tuple(modes)


def _set_mode(measure: Measure, mode: RequestedAggregation) -> Measure:
    if measure.mode in {"average", "total"} and measure.key not in _FIXED_COUNTS:
        return Measure(key=measure.key, mode=mode)
    changes = _SHOT_AVERAGE if mode == "average" else _SHOT_TOTAL
    if updated := changes.get(measure.mode):
        return Measure(key=measure.key, mode=updated)
    return measure


def _named_shots(clauses: tuple[_Clause, ...]) -> tuple[Measure, ...]:
    shots = [tuple(key for key in clause.keys if key in SHOTS) for clause in clauses]
    names = [i for i, keys in enumerate(shots) if keys]
    if not names:
        return ()
    hints = [
        _shot_modes(clause.text, implicit_percentage=bool(keys))
        for clause, keys in zip(clauses, shots, strict=True)
    ]
    qualifiers = [i for i in names if hints[i]]
    units = [i for i, clause in enumerate(clauses) if clause.mode]
    found: dict[Measure, None] = {}
    for i, clause in enumerate(clauses):
        keys, modes = shots[i], hints[i]
        if not keys:
            if clause.keys or not modes:
                continue
            owner = min(names, key=lambda j: abs(j - i))
            keys = shots[owner]
        elif not modes:
            nearby = _nearby(qualifiers, i)
            modes = hints[nearby] if nearby is not None and not clause.mode else ("made",)
        unit = _nearby(units, i)
        basis = (clauses[unit].mode if unit is not None else None) or "total"
        for key in keys:
            for mode in modes:
                found[_set_mode(Measure(key=key, mode=mode), basis)] = None
    return tuple(found)


def measures_in(question: str) -> tuple[Measure, ...]:
    clauses = _clauses(question)
    units = [i for i, clause in enumerate(clauses) if clause.mode]
    found: dict[Measure, None] = {}
    for i, clause in enumerate(clauses):
        nearest = _nearby(units, i)
        mode = (clauses[nearest].mode if nearest is not None else None) or "total"
        for key in clause.keys:
            if key in SHOTS:
                continue
            chosen: Mode = (
                "percentage" if key in _RESULT_RATES else "total" if key in _FIXED_COUNTS else mode
            )
            if (
                nearest is None
                and key == "points"
                and re.search(r"\b(?:scoring|scored? (?:more|less|fewer))\b", clause.text)
            ):
                chosen = "average"
            found[Measure(key=key, mode=chosen)] = None
    found.update(dict.fromkeys(_named_shots(clauses)))
    return tuple(found)


def referenced_shot_measures(question: str, previous: tuple[Measure, ...]) -> tuple[Measure, ...]:
    shots = tuple(m for m in previous if m.key in SHOTS)
    if not shots:
        return ()
    clauses = _clauses(question)
    if any(key != "games" for clause in clauses for key in clause.keys):
        return ()
    bases: dict[str, RequestedAggregation] = dict.fromkeys((m.key for m in shots), "total")
    bases.update(dict.fromkeys((m.key for m in shots if m.mode in _SHOT_TOTAL), "average"))
    found: dict[Measure, None] = {}
    for clause in clauses:
        if clause.keys:
            continue
        modes = _shot_modes(clause.text)
        if modes:
            for key, previous_basis in bases.items():
                for mode in modes:
                    measure = Measure(key=key, mode=mode)
                    found[_set_mode(measure, clause.mode or previous_basis)] = None
        elif clause.mode:
            found.update(dict.fromkeys(switch_mode(previous, clause.mode)))
    return tuple(found)


def switch_mode(
    measures: tuple[Measure, ...], mode: RequestedAggregation | None
) -> tuple[Measure, ...]:
    if mode is None:
        return measures
    return tuple(dict.fromkeys(_set_mode(measure, mode) for measure in measures))


def previous_set(scope: ResolvedQuery, saved: dict[str, Any]) -> MeasureSet:
    if data := saved.get("measure_set"):
        return MeasureSet.model_validate(data)
    comparison = scope.comparison
    axis: Axis | None = None
    opponents: tuple[str, ...] = ()
    if comparison:
        match comparison.groups[0].kind:
            case "season_phase":
                axis = "phase"
            case "home_away":
                axis = "venue"
            case "opponent":
                axis = "opponent"
                opponents = tuple(g.opponent_id for g in comparison.groups if g.opponent_id)
    key = scope.metric or (comparison.metric if comparison else None)
    if scope.operation == "team_record":
        key = "record"
    if not key and comparison:
        key = {"record": "record", "points_per_game": "points", "points": "points"}.get(
            comparison.team_metric or ""
        )
    mode = scope.aggregation or (comparison.aggregation if comparison else None) or "total"
    if comparison and comparison.team_metric == "points_per_game":
        mode = "average"
    measures = (Measure(key=key, mode=mode),) if key in COUNTS else ()
    return MeasureSet(measures=measures, axes=(axis,) if axis else (), opponents=opponents)
