"""Computed results as named facts. A figure keeps its unit and scope wherever it is used."""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.stats.expressions import parse
from app.stats.plan import PLACE, Plan, Query, Result, Table

MAX_LISTED = 12
CLOCK = "clock"
_PERCENTS = {"pct", "ts", "efg", "share"}
_POINTS = " percentage points"
_DAY = re.compile(r"\d{4}-\d\d-\d\d$")


@dataclass(frozen=True)
class Fact:
    """`text` is what a fan reads in place of the tag."""

    tag: str
    text: str
    # What the figure is, when the text alone does not say.
    label: str = ""

    def line(self) -> str:
        return f"{{{self.tag}}} = {self.text}" + (f" ({self.label})" if self.label else "")


@lru_cache(maxsize=1)
def _teams() -> dict[str, str]:
    path = Path(__file__).resolve().parents[1] / "core" / "seed" / "teams.json"
    return {team["id"]: team["name"] for team in json.loads(path.read_text(encoding="utf-8"))}


def show(value: Any, unit: str = "", decimals: int = 1) -> str:
    if value is None:
        return "not recorded"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if unit == CLOCK:
        return _clock(value)
    if isinstance(value, int | float):
        whole = float(value).is_integer() and not unit
        return f"{int(value) if whole else format(value, f'.{decimals}f')}{unit}"
    text = str(value)
    if _DAY.fullmatch(text):
        day = date.fromisoformat(text)
        return f"{day:%B} {day.day}, {day.year}"
    return _teams().get(text, text)


def _clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d} left"


def _unit(
    node: ast.AST, of: Callable[[ast.Attribute | ast.Name], tuple[str, int]]
) -> tuple[str, int]:
    """Read the unit from how the figure was calculated, not from what it was called."""
    match node:
        case ast.Attribute() | ast.Name():
            return (CLOCK, 0) if getattr(node, "id", "") == CLOCK else of(node)
        case ast.Call(func=ast.Name(id=name)):
            return ("%", 1) if name in _PERCENTS else ("", 2 if name == "corr" else 1)
        case ast.BinOp(op=ast.Sub(), left=left, right=right):
            sides = _unit(left, of), _unit(right, of)
            return (_POINTS, 1) if [s[0] for s in sides] == ["%", "%"] else max(sides)
        case ast.BinOp(op=ast.Div(), left=left):
            return ("%", 1) if _by_hundred(left) else ("", 2)
        case ast.BinOp(op=ast.Mult()):
            return ("%", 1) if _by_hundred(node) else ("", 1)
        case ast.UnaryOp(operand=inner):
            return _unit(inner, of)
    return "", 1


def _by_hundred(node: ast.AST) -> bool:
    return any(isinstance(n, ast.Constant) and n.value == 100 for n in ast.walk(node))


def _scope(query: Query, table: Table, plan: Plan, current: str) -> str:
    """Say what was counted, in the plan's own terms."""
    ids = {q.id for q in plan.queries}
    if query.rows in ids:
        return f"from {query.rows}"
    parts = [" and ".join(query.season) or current]
    parts.append({"combined": "regular season and playoffs"}.get(query.phase, query.phase))
    text = " ".join(parts) + f", {table.games} games counted"
    if query.where:
        text += f", where {' and '.join(query.where)}"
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


def found(plan: Plan, result: Result, current: str) -> Found:
    units: dict[str, dict[str, tuple[str, int]]] = {}
    facts: list[Fact] = []
    lines = [f"What was calculated: {plan.want}"] if plan.want else []
    plain: list[str] = []
    if plan.verdict and result.verdict is not None:
        claim = plan.claim or "what the fan said"
        lines.append(f'Checked: "{claim}" is {"TRUE" if result.verdict else "FALSE"}.')
        plain.append(f"{claim[:1].upper()}{claim[1:]}: {'yes' if result.verdict else 'no'}.")

    def known(node: ast.Attribute | ast.Name) -> tuple[str, int]:
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            return units.get(node.value.id, {}).get(node.attr, ("", 1))
        return units.get("", {}).get(getattr(node, "id", ""), ("", 1))

    tables: list[str] = []
    for query in plan.queries:
        table = result.tables[query.id]
        source = units.get(query.rows, {})
        units[query.id] = {
            name: _unit(parse(text), lambda n, s=source: s.get(getattr(n, "id", ""), ("", 1)))
            for name, text in query.select.items()
        }
        tables.append(f"{query.id}: {_scope(query, table, plan, current)}")
        if not table.rows:
            tables.append("  nothing matched")
        for number, row in enumerate(table.rows[:MAX_LISTED], 1):
            middle = f"{query.id}." if len(table.rows) == 1 else f"{query.id}.{number}."
            shown = []
            for name in table.columns:
                if name == PLACE and len(table.rows) == 1:
                    continue
                unit, decimals = units[query.id].get(name, ("", 1))
                value = show(row[name], unit, decimals)
                if isinstance(row[name], bool) or row[name] is None:
                    # Something to say in words, not a figure to drop into a sentence.
                    shown.append(f"{_words(name)}: {value}")
                    continue
                fact = Fact(middle + name, value, _words(name))
                facts.append(fact)
                shown.append(fact.line())
            tables.append("  " + "; ".join(shown))
        if len(table.rows) > MAX_LISTED:
            tables.append(f"  and {len(table.rows) - MAX_LISTED} more rows not listed")
        tables += [f"  Note: {note}" for note in table.notes]
    units[""] = {}
    for name, text in plan.answer.items():
        if name not in result.answer:
            continue
        unit = units[""][name] = _unit(parse(text), known)
        value = result.answer[name]
        listed = value[:MAX_LISTED] if isinstance(value, list) else [value]
        shown_value = " and ".join(show(item, *unit) for item in listed) or "none"
        if isinstance(value, list | bool) or value is None:
            lines.append(f"{_words(name)}: {shown_value}")
        else:
            fact = Fact(name, shown_value, _words(name))
            facts.append(fact)
            lines.append(fact.line())
        plain.append(f"{_words(name)[:1].upper()}{_words(name)[1:]}: {shown_value}.")
    if not plan.answer:
        only = [fact for fact in facts if "." in fact.tag][:MAX_LISTED]
        plain += [f"{f.label[:1].upper()}{f.label[1:]}: {f.text}." for f in only]
    rules = " ".join(rule for query in plan.queries for rule in (*query.where, *query.having))
    cutoffs = frozenset(map(int, re.findall(r"(?<![\w.'-])\d{1,3}(?![\w.'-])", rules)))
    return Found(tuple(facts), (*lines, *tables), " ".join(plain), cutoffs)


def index(facts: Iterable[Fact]) -> Mapping[str, Fact]:
    return {fact.tag.lower(): fact for fact in facts}


def listing(facts: Sequence[Fact]) -> str:
    return "; ".join(fact.line() for fact in facts)
