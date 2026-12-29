"""Reduce verified measurements, never prose, into one publishable result."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from itertools import groupby
from operator import attrgetter
from typing import Any

from app.conversation.measure_calculation import Population, _label, measured_value, sample_label
from app.conversation.measure_request import SHOTS, Measure, MeasureSet
from app.conversation.publication import PublishedClaim, record_margin
from app.conversation.result_math import ResultOperation
from app.services.evidence_contracts import VerifiedClaim
from app.services.player_identity import named_players
from app.services.query_operations import normalize_text
from app.services.query_resolution import ResolvedQuery
from app.services.team_aliases import team_ids_in_text

_TOTALS = {"total", "made", "attempted"}
_SPLITS = {
    "venue": ("home_away", {"home": "At home", "away": "Away"}, r"\b(home|road|away)\b"),
    "outcome": ("game_result", {"W": "In wins", "L": "In losses"}, r"\b(wins?|loss(?:es)?)\b"),
    "phase": (
        "season_type",
        {"regular": "Regular season", "playoffs": "Playoffs"},
        r"\b(regular|playoffs?|postseason)\b",
    ),
}


@dataclass(frozen=True)
class Answer:
    claim: PublishedClaim
    anchor: dict[str, Any]
    leader: str | None = None


def grouped_result(
    claims: list[VerifiedClaim],
    anchor: dict[str, Any],
    *,
    leader: str | None = None,
    lead: str = "",
) -> Answer:
    first = claims[0]
    identity = first.claim_id
    if len(claims) > 1:
        identity = hashlib.sha256(" ".join(c.claim_id for c in claims).encode()).hexdigest()
    return Answer(
        PublishedClaim(
            authority=identity,
            text=lead + " ".join(claim.statement for claim in claims),
            record_margin=record_margin(claims),
            subject=first.subject_id if len({claim.subject_id for claim in claims}) == 1 else None,
            game_ids=frozenset(gid for claim in claims for gid in claim.game_ids or ()),
        ),
        anchor,
        leader,
    )


@dataclass(frozen=True)
class _Row:
    name: str
    value: float
    claim: VerifiedClaim


def _unit(measure: Measure) -> str:
    if measure.mode == "percentage":
        return "percentage points"
    if measure.key in SHOTS:
        verb = "made" if measure.mode.startswith("made") else "attempted"
        noun = f"{verb} {SHOTS[measure.key][1]}"
    else:
        noun = measure.key.replace("_", " ")
    return noun if measure.mode in _TOTALS else f"{noun} per game"


def _amount(number: float, measure: Measure) -> str:
    if measure.mode in _TOTALS:
        return f"{number:g}"
    if 0 < abs(number) < 0.05:
        return f"{number:.2g}"
    # Subtract unrounded rates. Quantize only the answer, not either operand.
    return str(Decimal(str(round(number, 10))).quantize(Decimal("0.1"), ROUND_HALF_UP))


def window_difference(spec: MeasureSet, claims: list[VerifiedClaim]) -> str:
    if len(spec.measures) != 1 or len(claims) != 2:
        return ""
    measure = spec.measures[0]
    recent, prior = (measured_value(claim, measure) for claim in claims)
    if recent is None or prior is None:
        return ""
    if recent == prior:
        return "No change between those stretches. "
    gap = _amount(abs(recent - prior), measure)
    direction = "higher" if recent > prior else "lower"
    return f"The more recent stretch was {gap} {_unit(measure)} {direction}. "


def _verdict(asked: bool, true: bool) -> str:
    return ("Yes. " if true else "No. ") if asked else ""


def _first_named(question: str, rows: list[_Row], spec: MeasureSet) -> str | None:
    # Resolution returns sorted database IDs, not the subject of the proposition.
    if not spec.axes:
        names = named_players((row.name for row in rows), question)
        return names[0] if names else None
    axis = spec.axes[0]
    if axis == "opponent":
        first = team_ids_in_text(re.split(r"\bthan\b", question, flags=re.I)[0]) - {"NYK"}
        return f"Against {next(iter(first))}" if len(first) == 1 else None
    match = re.search(_SPLITS[axis][2], normalize_text(question))
    if not match:
        return None
    return rows[0 if match[0] in {"home", "win", "wins", "regular"} else 1].name


def _gap(
    op: ResultOperation, question: str, rows: list[_Row], spec: MeasureSet, measure: Measure
) -> str | None:
    if len(rows) != 2:
        return None
    high, low = sorted(rows, key=attrgetter("value"), reverse=True)
    winner = low if op.lower else high
    if high.value == low.value:
        return _verdict(op.yes_no, False) + "It's a tie."
    first = _first_named(question, rows, spec) if op.yes_no else None
    if op.yes_no and first not in {high.name, low.name}:
        return None
    difference = _amount(high.value - low.value, measure)
    verdict = _verdict(op.yes_no, first == winner.name)
    gap = f"{difference} {_unit(measure)}"
    if spec.axes:
        basis = {"average": "average", "total": "total"}.get(measure.mode, "rate")
        direction = "lower" if op.lower else "higher"
        return f"{verdict}{winner.name}, the {basis} was {gap} {direction}."
    return f"{verdict}{winner.name} {'trailed' if op.lower else 'led'} by {gap}."


def _split_details(rows: list[_Row], measure: Measure, subject: str, scope: ResolvedQuery) -> str:
    """State shared context once, keeping each value beside its own denominator."""
    if measure.mode not in {"average", "total"} or measure.key in SHOTS:
        return " ".join(r.claim.statement for r in rows)
    season = rows[0].claim.season
    context = _label(Population("", scope), season)
    player = rows[0].claim.subject_id != "team:NYK"
    verb = "averaged" if measure.mode == "average" else "had"
    unit = _unit(measure) if measure.mode == "average" else f"total {_unit(measure)}"
    parts = []
    for row in rows:
        label = row.name[0].lower() + row.name[1:]
        sample = sample_label(row.claim.sample_size or 0, player)
        parts.append(f"{_amount(row.value, measure)} {unit} {label} ({sample})")
    return f"{subject} {verb} {' and '.join(parts)} in the {context}."


def _ranking(op: ResultOperation, rows: list[_Row]) -> str:
    rows.sort(key=attrgetter("value"), reverse=not op.lower)
    position = 1
    tied_positions = False
    for _, group in groupby(rows, attrgetter("value")):
        names = [row.name for row in group]
        label = " and ".join(names)
        tied = len(names) > 1
        if position == op.ordinal:
            place = {1: "lowest" if op.lower else "highest", 2: "second", 3: "third"}.get(
                position, f"{position}th"
            )
            return f"{label} {'tied for' if tied else 'was'} {place}."
        tied_positions |= tied
        position += len(names)
    if op.ordinal is not None:
        return f"No one ranked at position {op.ordinal} in that group."
    order = "Lowest to highest" if op.lower else "Highest to lowest"
    return f"{order}{' (including ties)' if tied_positions else ''}:"


def _season_change(
    op: ResultOperation,
    question: str,
    spec: MeasureSet,
    measure: Measure,
    current: list[_Row],
    before: list[_Row],
) -> str | None:
    if spec.axes or op.kind not in {"gap", "change"}:
        return None
    old = {row.claim.subject_id: row.value for row in before}
    if len(old) != len(current) or set(old) != {row.claim.subject_id for row in current}:
        return None
    changes = [
        _Row(row.name, round(row.value - old[row.claim.subject_id], 10), row.claim)
        for row in current
    ]
    unit = _unit(measure)
    if len(changes) == 1:
        change = changes[0]
        lower = op.decline or op.lower
        answer = _verdict(op.yes_no, change.value < 0 if lower else change.value > 0)
        if not change.value:
            return answer + "No change between the two seasons."
        direction = "higher" if change.value > 0 else "lower"
        amount = _amount(abs(change.value), measure)
        if measure.mode not in _TOTALS and measure.mode != "percentage":
            unit = "per game"
        verb = "were" if change.claim.subject_id == "team:NYK" else "was"
        return (
            f"{answer}In {change.claim.season}, {change.name} {verb} {amount} {unit} {direction}."
        )
    if len(changes) != 2 or op.kind != "change":
        return None
    first = _first_named(question, changes, spec) if op.yes_no else None
    if op.yes_no and not first:
        return None
    # A drop of 8 is larger than a drop of 4, even if the latter rate ended lower.
    changes.sort(key=attrgetter("value"), reverse=op.decline == op.lower)
    a, b = changes
    matches = a.value < 0 if op.decline else a.value > 0
    answer = _verdict(op.yes_no, matches and a.value != b.value and first == a.name)
    if a.value == b.value:
        answer += "They tied. "
    elif matches:
        action = "fell" if op.decline else "rose"
        degree = "less" if op.lower else "more"
        if b.value < 0 if op.decline else b.value > 0:
            gap = _amount(abs(a.value - b.value), measure)
            return (
                f"{answer}{a.name} {action} {_amount(abs(a.value), measure)} {unit}, "
                f"{gap} {unit} {degree} than {b.name} ({_amount(abs(b.value), measure)})."
            )
    elif not (b.value < 0 if op.decline else b.value > 0):
        answer += "Neither fell. " if op.decline else "Neither rose. "
    parts = []
    for row in changes:
        if not row.value:
            parts.append(f"{row.name} was unchanged")
        else:
            direction = "down" if row.value < 0 else "up"
            parts.append(f"{row.name} was {direction} {_amount(abs(row.value), measure)} {unit}")
    return answer + "; ".join(parts) + "."


def _list(rows: list[_Row], measure: Measure, scope: ResolvedQuery) -> str:
    # Named players share the scope but not necessarily the denominator.
    heading = _label(Population("", scope), rows[0].claim.season)
    unit = _unit(measure)
    players = []
    for row in rows:
        sample = sample_label(row.claim.sample_size or 0, True)
        value = _amount(row.value, measure)
        if measure.mode == "percentage":
            unit = SHOTS[measure.key][1]
            assert isinstance(row.claim.value, dict)
            shooting = row.claim.value[f"{measure.key}:percentage"]["value"]
            sample = f"{shooting['made']} of {shooting['attempted']}, {sample}"
            value += "%"
        players.append(f"{row.name} {value} ({sample})")
    return f"{unit.capitalize()}, {heading}: {'; '.join(players)}."


def _season_details(
    before: list[_Row], now: list[_Row], measure: Measure, scopes: dict[str, ResolvedQuery]
) -> str:
    old, new = before[0].claim.season, now[0].claim.season
    start, end = (_label(Population("", scopes[s]), s) for s in (old, new))
    if start.removesuffix(f" ({old})") != end.removesuffix(f" ({new})"):
        return " ".join(
            _list(rows, measure, scopes[rows[0].claim.season]) for rows in (before, now)
        )
    previous = {r.name: r.value for r in before}
    percent = measure.mode == "percentage"
    suffix = "%" if percent else ""
    label = SHOTS[measure.key][1] if percent and measure.key in SHOTS else _unit(measure)
    lines = [
        f"{r.name} went from {_amount(previous[r.name], measure)}{suffix} "
        f"to {_amount(r.value, measure)}{suffix}"
        for r in now
    ]
    scope = start.removesuffix(f" ({old})")
    return f"{label.capitalize()}, {scope}, {old} to {new}: {'; '.join(lines)}."


def result_claim(
    operation: ResultOperation,
    question: str,
    spec: MeasureSet,
    claims: list[VerifiedClaim],
    roster: dict[int, str],
    scopes: dict[str, ResolvedQuery],
    *,
    reverse: bool = False,
) -> PublishedClaim | None:
    if len(spec.measures) != 1 or len(claims) < 2:
        return None
    measure = spec.measures[0]
    if measure.key == "record":
        return None
    seasons: dict[str, list[_Row]] = {}
    missing = False
    for claim in claims:
        assert claim.subject_id
        name = (
            "the Knicks"
            if claim.subject_id == "team:NYK"
            else roster[int(claim.subject_id.removeprefix("player:"))]
        )
        if spec.axes:
            axis = spec.axes[0]
            if axis == "opponent":
                name = f"Against {claim.filters['opponent_id']}"
            else:
                field, labels, _ = _SPLITS[axis]
                key = claim.season_type if axis == "phase" else claim.filters[field]
                name = labels.get(key, "") if key else ""
        value = measured_value(claim, measure)
        if value is None:
            missing = True
            break
        seasons.setdefault(claim.season, []).append(_Row(name, value, claim))
    details = ""
    if missing:
        lead = "There isn't enough data to compare those results."
    elif len(seasons) == 2:
        newer, older = sorted(seasons, reverse=True)
        current, before = (
            (seasons[older], seasons[newer]) if reverse else (seasons[newer], seasons[older])
        )
        lead = _season_change(operation, question, spec, measure, current, before)
        if lead and len(current) > 1:
            details = _season_details(before, current, measure, scopes)
    else:
        rows = next(iter(seasons.values()))
        if len({r.name for r in rows}) != len(rows):
            return None
        if operation.kind == "rank":
            lead = _ranking(operation, rows)
        elif operation.kind == "combine":
            if spec.axes or measure.mode not in _TOTALS or measure.key == "games":
                return None
            total = _amount(sum(r.value for r in rows), measure)
            lead = f"They combined for {total} {_unit(measure)}."
        elif operation.kind == "gap":
            lead = _gap(operation, question, rows, spec, measure)
        else:
            return None
        if not spec.axes:
            details = _list(rows, measure, scopes[rows[0].claim.season])
        elif operation.kind == "gap" and spec.axes != ("phase",):
            subject_id = rows[0].claim.subject_id
            assert subject_id
            subject = (
                "The Knicks" if subject_id == "team:NYK" else roster[int(subject_id.split(":")[1])]
            )
            details = _split_details(rows, measure, subject, scopes[rows[0].claim.season])
        else:
            details = " ".join(r.claim.statement for r in rows)
    if not lead:
        return None
    details = details or " ".join(c.statement for c in claims)
    subjects = {c.subject_id for c in claims}
    text = f"{lead} {details}"
    source = " ".join(c.claim_id for c in claims)
    identity = hashlib.sha256(f"{source} {text}".encode()).hexdigest()
    return PublishedClaim(
        authority=f"result:{identity}",
        text=text,
        subject=next(iter(subjects)) if len(subjects) == 1 else None,
        game_ids=frozenset(gid for c in claims for gid in c.game_ids or ()),
    )
