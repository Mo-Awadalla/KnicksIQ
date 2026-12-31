"""Computed results as named facts. A figure keeps its unit and scope wherever it is used."""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.stats.compare import comparisons
from app.stats.expressions import parse
from app.stats.plan import PLACE, Plan, Query, Result, Table

MAX_LISTED = 12
_PERCENTS = {"pct", "share", "ts", "efg", "opp_ts", "opp_efg"}
_KEEPS = {"abs", "min", "max", "first", "last", "total", "sum"}
_AVERAGES = {"avg", "median", "stdev", "per36"}
_DAY = re.compile(r"\d{4}-\d\d-\d\d$")


@dataclass(frozen=True)
class Fact:
    """`text` is what a fan reads in place of the tag."""

    tag: str
    text: str
    # What the figure is, when the text alone does not say.
    label: str = ""
    # Wording a sentence must have for this figure to be true, as (pattern, words to add).
    scopes: tuple[tuple[str, str], ...] = ()
    # Counts every game or row, so it is never half of a record.
    total: bool = False
    # The one player it describes, if it describes one.
    about: str = ""
    # How it was counted, for whoever words it. A short name can't say whose threes they were.
    how: str = ""

    def line(self) -> str:
        words = " ".join([self.label, *(words for _, words in self.scopes)]).strip()
        words += f": {self.how}" if self.how else ""
        return f"{{{self.tag}}} = {self.text}" + (f" ({words})" if words else "")


@lru_cache(maxsize=1)
def _teams() -> dict[str, str]:
    path = Path(__file__).resolve().parents[1] / "core" / "seed" / "teams.json"
    return {team["id"]: team["name"] for team in json.loads(path.read_text(encoding="utf-8"))}


def _ordinal(value: float) -> str:
    number = int(value)
    ending = "th" if number % 100 in {11, 12, 13} else {1: "st", 2: "nd", 3: "rd"}.get(number % 10)
    return f"{number}{ending or 'th'}"


def quarter_name(value: float) -> str:
    if value <= 4:
        return _ordinal(value)
    return "overtime" if value == 5 else f"overtime {int(value) - 4}"


def _clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d} left"


@dataclass(frozen=True)
class Unit:
    suffix: str = ""
    # None shows a whole number as one, and anything else to one place.
    decimals: int | None = None
    words: Callable[[float], str] | None = None


PLAIN, AVERAGE, RATIO = Unit(), Unit("", 1), Unit("", 2)
PERCENT, POINTS = Unit("%", 1), Unit(" percentage points", 1)
_SPOKEN = {
    "clock": Unit(words=_clock),
    "quarter": Unit(words=quarter_name),
    PLACE: Unit(words=_ordinal),
}


def show(value: Any, unit: Unit = PLAIN, close: Collection[Any] = ()) -> str:
    if value is None:
        return "not recorded"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int | float):
        if unit.words:
            return unit.words(value)
        if unit.decimals is None and float(value).is_integer():
            return str(int(value))
        places = 1 if unit.decimals is None or abs(value) >= 5 else unit.decimals
        # A small gap must not read as no gap at all.
        places = 2 if value in close or 0 < abs(value) < 0.05 else places
        return f"{value:.{places}f}{unit.suffix}"
    text = str(value)
    if _DAY.fullmatch(text):
        day = date.fromisoformat(text)
        return f"{day:%B} {day.day}, {day.year}"
    return _teams().get(text, text)


def _unit(node: ast.AST, of: Callable[[ast.Attribute | ast.Name], Unit]) -> Unit:
    """Read the unit from how the figure was calculated, not from what it was called."""
    match node:
        case ast.Attribute() | ast.Name():
            return of(node)
        case ast.Call(func=ast.Name(id=name), args=inner):
            if name in _PERCENTS:
                return PERCENT
            if name in _KEEPS and inner:
                return _unit(inner[0], of)
            return {"corr": RATIO, **dict.fromkeys(_AVERAGES, AVERAGE)}.get(name, PLAIN)
        case ast.BinOp(op=ast.Sub(), left=left, right=right):
            sides = _unit(left, of), _unit(right, of)
            if sides == (PERCENT, PERCENT):
                return POINTS
            return next((side for side in sides if side.decimals), PLAIN)
        case ast.BinOp(op=ast.Mult() | ast.Div()):
            return _ratio(node)
        case ast.UnaryOp(operand=inner):
            return _unit(inner, of)
        case ast.IfExp(body=inner):
            return _unit(inner, of)
    return PLAIN


def _ratio(node: ast.BinOp) -> Unit:
    divisions = [
        n for n in ast.walk(node) if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div)
    ]
    if not any(isinstance(n, ast.Constant) and n.value == 100 for n in ast.walk(node)):
        return RATIO if divisions else PLAIN
    # Points per 100 possessions is a rate. A share divides like by like.
    rate = any(_points(d.left) and not _points(d.right) for d in divisions)
    return AVERAGE if rate else PERCENT


def _points(node: ast.AST) -> bool:
    names = {
        n.id if isinstance(n, ast.Name) else n.attr
        for n in ast.walk(node)
        if isinstance(n, ast.Name | ast.Attribute)
    }
    return any(re.search(r"points|margin|plus_minus|pts|net", name) for name in names)


def _scope(query: Query, table: Table, plan: Plan, current: str) -> str:
    """Say what was counted, in the plan's own terms."""
    ids = {q.id for q in plan.queries}
    if query.rows in ids:
        return f"from {query.rows}"
    parts = [" and ".join(query.season) or current]
    parts.append({"combined": "regular season and playoffs"}.get(query.phase, query.phase))
    text = " ".join(parts) + f", {table.games} games match"
    if query.where:
        rules = " and ".join(query.where)
        text += ", where " + re.sub(r"(?<=['\"])[A-Z]{3}(?=['\"])", lambda m: show(m[0]), rules)
    if query.take:
        end = "last" if query.take.last else "first"
        text += f", {end} {query.take.last or query.take.first or 'games'}"
        text += f" after skipping {query.take.skip}" if query.take.skip else ""
    return text


def _words(name: str) -> str:
    return name.replace("_", " ")


@dataclass(frozen=True)
class Found:
    """Everything the writer may say about one calculation."""

    facts: tuple[Fact, ...]
    lines: tuple[str, ...]
    plain: str
    # Whole numbers the plan filtered on.
    cutoffs: frozenset[int] = frozenset()
    # Games and rows behind each table.
    sizes: frozenset[int] = frozenset()


_WINS = re.compile(r"(?:count|sum)\(won(?:and(.+))?\)$")


def _records(query: Query) -> list[tuple[str, str, str, bool]]:
    """Wins paired with the losses, or all the games, counted under the same condition."""
    named = {text.replace(" ", ""): name for name, text in query.select.items()}
    pairs = []
    for text, wins in named.items():
        if not (match := _WINS.match(text)):
            continue
        rule = match[1] or ""
        name = f"{wins}_record" if rule else "record"
        losses = named.get(f"count(notwonand{rule})" if rule else "count(notwon)")
        if other := losses or named.get(f"count({rule})"):
            pairs.append((name, wins, other, not losses))
    return pairs


# Columns of a player's row that describe the game or a team, not him.
_NOT_HIS = re.compile(
    r"\b(?:team_|opp_|lead|season|month)\w*|\b(?:us|them|won|margin|date|team|opponent|quarter|clock|"
    r"home|run|bench|overtimes|text)\b"
)
# Whose figure it is when it covers everyone who played.
TEAM = "the Knicks"
_ONE_TEAM = re.compile(r"opponent\s*==\s*['\"](.+)['\"]$")
_ONE_PLAYER = re.compile(r"player\s*==\s*['\"](.+)['\"]$")


def _about(query: Query, earlier: Mapping[str, str]) -> str:
    named = [match[1] for rule in query.where if (match := _ONE_PLAYER.match(rule.strip()))]
    return named[0] if len(named) == 1 else earlier.get(query.rows, "")


def _score(query: Query, row: Mapping[str, Any]) -> str:
    """One final score, winner first and named, so it can't be read backwards."""
    named = {text.strip(): name for name, text in query.select.items()}
    if query.rows != "team_games" or not {"points", "opp_points"} <= named.keys():
        return ""
    ours, theirs = row[named["points"]], row[named["opp_points"]]
    if ours is None or theirs is None:
        return ""
    single = [match[1] for rule in query.where if (match := _ONE_TEAM.match(rule.strip()))]
    opponent = row.get(named.get("opponent", ""), single[0] if len(single) == 1 else "")
    sides = [(ours, "Knicks"), (theirs, show(opponent) if opponent else "opponent")]
    return ", ".join(f"{team} {int(points)}" for points, team in sorted(sides, reverse=True))


def _rows(
    query: Query,
    table: Table,
    units: Mapping[str, Unit],
    subject: str,
    close: Collection[Any],
) -> tuple[list[Fact], list[str]]:
    facts: list[Fact] = []
    lines = [] if table.rows else ["  nothing matched"]
    records = _records(query)
    for number, row in enumerate(table.rows[:MAX_LISTED], 1):
        middle = f"{query.id}." if len(table.rows) == 1 else f"{query.id}.{number}."
        shown = []
        about = str(row.get("player") or subject)
        for name in table.columns:
            if name == PLACE and len(table.rows) == 1:
                continue
            value = show(row[name], units.get(name, PLAIN), close)
            if isinstance(row[name], bool) or row[name] is None:
                # Something to say in words, not a figure to drop into a sentence.
                shown.append(f"{_words(name)}: {value}")
                continue
            every = query.select.get(name, "").replace(" ", "") == "count()"
            whose = "" if _NOT_HIS.search(query.select.get(name, name)) else about
            whose = "" if every else whose
            if not about and query.rows in {"team_games", "plays"} and not row.get("team"):
                whose = TEAM
            how = query.select.get(name, name)
            how = "" if how == name else how
            facts.append(Fact(middle + name, value, _words(name), (), every, whose, how))
            if name == PLACE:
                facts[-1] = replace(facts[-1], label=f"place among the {table.ranked} compared")
            shown.append(facts[-1].line())
        if score := _score(query, row):
            facts.append(Fact(f"{middle}score", score, "the final score, names included"))
            shown.append(facts[-1].line())
        for name, wins, other, every in records:
            lost = row[other] - row[wins] if every else row[other]
            how = f"wins-losses, from {wins}"
            facts.append(Fact(f"{middle}{name}", f"{row[wins]}-{lost}", how))
            shown.append(facts[-1].line())
        lines.append("  " + "; ".join(shown))
    if len(table.rows) > MAX_LISTED:
        lines.append(f"  and {len(table.rows) - MAX_LISTED} more rows not listed")
    elif table.ranked > len(table.rows):
        lines.append(f"  the first {len(table.rows)} of {table.ranked}, the rest not listed")
    notes = list(table.notes)
    for only, words in (("won", "won"), ("not won", "lost")):
        if only in (rule.strip() for rule in query.where):
            notes.append(f"only games the Knicks {words} were looked at, so this is not a record")
    if query.rows == "team_games" and "opponent" in query.group:
        notes.append("wins and margins here are the Knicks' against each team, not its own record")
    return facts, lines + [f"  Note: {note}" for note in notes]


def _cutoffs(plan: Plan) -> frozenset[int]:
    parts: list[str] = []
    for query in plan.queries:
        parts += [*query.where, *query.having, *query.select.values(), str(query.limit)]
        parts += [f"{query.take.last} {query.take.first}"] if query.take else []
    numbers = re.findall(r"(?<![\w.'-])\d{1,3}(?![\w.'-])", " ".join(parts))
    return frozenset(map(int, numbers))


def _how(text: str, plan: Plan) -> str:
    """The calculation behind an answer: the column it copies, or its own arithmetic."""
    query, _, name = text.strip().partition(".")
    columns = {q.id: q.select for q in plan.queries}.get(query, {})
    return columns.get(name, text)


def _shared(text: str, abouts: Mapping[str, str]) -> str:
    """Whose figure an answer is, when everything in it belongs to one player."""
    refs = [n for n in ast.walk(parse(text)) if isinstance(n, ast.Attribute)]
    owners = {abouts.get(n.value.id, "") for n in refs if isinstance(n.value, ast.Name)}
    return owners.pop() if len(owners) == 1 else ""


def _units(plan: Plan, answered: Collection[str]) -> dict[str, dict[str, Unit]]:
    """Units by query and column. The answer's own names are under ""."""
    units: dict[str, dict[str, Unit]] = {}
    for query in plan.queries:
        source = units.get(query.rows, _SPOKEN)
        units[query.id] = _SPOKEN | {
            name: _unit(parse(text), lambda n, s=source: s.get(getattr(n, "id", ""), PLAIN))
            for name, text in query.select.items()
        }
    answer = units[""] = {}

    def known(node: ast.Attribute | ast.Name) -> Unit:
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            return units.get(node.value.id, {}).get(node.attr, PLAIN)
        return answer.get(getattr(node, "id", ""), PLAIN)

    # A line that could not be worked out was left out of the result.
    for name in answered:
        answer[name] = _unit(parse(plan.answer[name]), known)
    return units


def _answers(
    plan: Plan,
    result: Result,
    units: Mapping[str, Unit],
    abouts: Mapping[str, str],
    totals: Collection[str],
    close: Collection[Any],
) -> tuple[list[Fact], list[str], list[str]]:
    facts: list[Fact] = []
    lines: list[str] = []
    plain: list[str] = []
    for name, value in result.answer.items():
        text = plan.answer[name]
        values = value[:MAX_LISTED] if isinstance(value, list) else [value]
        shown = " and ".join(show(item, units[name], close) for item in values) or "none"
        if isinstance(value, list | bool) or value is None:
            lines.append(f"{_words(name)}: {shown}")
        else:
            every, whose = text.strip() in totals, _shared(text, abouts)
            fact = Fact(name, shown, _words(name), (), every, whose, _how(text, plan))
            facts.append(fact)
            lines.append(fact.line())
        plain.append(f"{_words(name)[:1].upper()}{_words(name)[1:]}: {shown}.")
    return facts, lines, plain


def found(plan: Plan, result: Result, current: str) -> Found:
    units = _units(plan, result.answer.keys())

    def amount(query: str, name: str, difference: float) -> str:
        unit = units[query].get(name, PLAIN)
        return show(difference, POINTS if unit == PERCENT else unit)

    compared, pairs = comparisons(plan, result, amount)
    # Figures that round to the same thing but aren't the same get another decimal.
    close = {v for a, b in pairs if a != b and show(a, AVERAGE) == show(b, AVERAGE) for v in (a, b)}
    # What he wants is the plan's reading of the question. The tables say what was really counted.
    lines = [f"What he wants to know: {plan.want}"] if plan.want else []
    plain: list[str] = []
    if plan.verdict and result.verdict is not None:
        claim = plan.claim or "what the fan said"
        lines.append(f'Checked: "{claim}" is {"TRUE" if result.verdict else "FALSE"}.')
        plain.append(f"{claim[:1].upper()}{claim[1:]}: {'yes' if result.verdict else 'no'}.")
    facts: list[Fact] = []
    tables: list[str] = []
    abouts: dict[str, str] = {}
    for query in plan.queries:
        table = result.tables[query.id]
        tables.append(f"{query.id}: {_scope(query, table, plan, current)}")
        subject = abouts[query.id] = _about(query, abouts)
        rows, listed = _rows(query, table, units[query.id], subject, close)
        if len(table.rows) == 1 and table.rows[0].get("player"):
            abouts[query.id] = str(table.rows[0]["player"])
        facts += rows
        tables += listed
    tables += [f"Compared: {line}" for line in compared]
    totals = {fact.tag for fact in facts if fact.total}
    answers, answer_lines, answer_plain = _answers(plan, result, units[""], abouts, totals, close)
    facts += answers
    plain += answer_plain
    if not plan.answer:
        plain += [f"{f.label[:1].upper()}{f.label[1:]}: {f.text}." for f in facts[:MAX_LISTED]]
    sizes = frozenset(n for t in result.tables.values() for n in (t.games, t.counted, t.ranked))
    return Found(
        tuple(facts), (*lines, *answer_lines, *tables), " ".join(plain), _cutoffs(plan), sizes
    )


def index(facts: Iterable[Fact]) -> Mapping[str, Fact]:
    return {fact.tag.lower(): fact for fact in facts}


def listing(facts: Sequence[Fact]) -> str:
    return "; ".join(fact.line() for fact in facts)
