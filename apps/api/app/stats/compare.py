"""Work out which side of a comparison is higher, so nobody has to judge it from two numbers."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from itertools import combinations
from typing import Any

from app.stats.expressions import aggregates, parse
from app.stats.plan import Plan, Query, Result, Row

MAX_LINES = 6
_DEFENSE = re.compile(r"\bopp_(?:points|fgm|threes|ts|efg)\b")
Side = tuple[str, Row]


def _sides(plan: Plan, result: Result) -> Iterator[tuple[Query, Side, Query, Side]]:
    """Two one-row tables, or the two rows of one grouped table."""
    single = [q for q in plan.queries if len(result.tables[q.id].rows) == 1]
    for one, two in combinations(single, 2):
        yield (
            one,
            (one.id, result.tables[one.id].rows[0]),
            two,
            (two.id, result.tables[two.id].rows[0]),
        )
    for query in plan.queries:
        rows = result.tables[query.id].rows
        if query.group and len(rows) == 2:
            names = [", ".join(f"{key} {row[key]}" for key in query.group) for row in rows]
            yield query, (names[0], rows[0]), query, (names[1], rows[1])


def comparisons(
    plan: Plan, result: Result, amount: Callable[[str, str, float], str]
) -> tuple[list[str], list[tuple[Any, Any]]]:
    """Lines saying which is higher, and the pairs of values that were set side by side."""
    lines: list[str] = []
    pairs: list[tuple[Any, Any]] = []
    for one, (left, first), two, (right, second) in _sides(plan, result):
        other: Mapping[str, str] = {text.replace(" ", ""): n for n, text in two.select.items()}
        words = []
        for name, text in one.select.items():
            match = other.get(text.replace(" ", ""))
            if match is None or not aggregates(parse(text)):
                continue
            a, b = first[name], second[match]
            if any(isinstance(v, bool) or not isinstance(v, int | float) for v in (a, b)):
                continue
            pairs.append((a, b))
            if a == b:
                words.append(f"{name} the same")
                continue
            way = "higher" if a > b else "lower"
            better = ""
            if _DEFENSE.search(text):
                better = " (worse defense)" if a > b else " (better defense)"
            words.append(f"{name} {amount(one.id, name, abs(a - b))} {way}{better}")
        if words:
            lines.append(f"{left} against {right}: {', '.join(words)}")
    return lines[:MAX_LINES], pairs
