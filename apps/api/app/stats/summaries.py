"""Summaries of one column: many values in, one value out, with unknown kept apart from zero."""

from __future__ import annotations

import statistics
from collections.abc import Callable, Iterable, Sequence
from typing import Any


def known(values: Iterable[Any]) -> list[Any]:
    return [value for value in values if value is not None]


def total(values: Sequence[Any]) -> Any:
    present = known(values)
    return sum(present) if present or not values else None


def ratio(top: Any, bottom: Any, scale: float = 1.0) -> float | None:
    return scale * top / bottom if top is not None and bottom else None


def longest(flags: Sequence[Any]) -> tuple[int, int]:
    """Length and first index of the longest run of true values."""
    best = start = length = 0
    for i, flag in enumerate(flags):
        length = length + 1 if flag else 0
        if length > best:
            best, start = length, i - length + 1
    return best, start


def _current(flags: Sequence[Any]) -> int:
    count = 0
    for flag in reversed(flags):
        if not flag:
            break
        count += 1
    return count


def correlation(left: Sequence[Any], right: Sequence[Any]) -> float | None:
    pairs = [(a, b) for a, b in zip(left, right, strict=True) if None not in (a, b)]
    if len(pairs) < 3:
        return None
    try:
        return statistics.correlation(*zip(*pairs, strict=True))
    except statistics.StatisticsError:
        return None


def _spread(values: list[Any]) -> float | None:
    return statistics.pstdev(values) if values else None


# One value per row in, one value per group out. Rows keep chronological order.
REDUCERS: dict[str, Callable[[Sequence[Any]], Any]] = {
    "sum": total,
    "avg": lambda v: ratio(sum(k), len(k)) if (k := known(v)) else None,
    "min": lambda v: min(known(v), default=None),
    "max": lambda v: max(known(v), default=None),
    "median": lambda v: statistics.median(k) if (k := known(v)) else None,
    "stdev": lambda v: _spread(known(v)),
    "first": lambda v: v[0] if v else None,
    "last": lambda v: v[-1] if v else None,
    "distinct": lambda v: len(set(known(v))),
    "longest": lambda v: longest(v)[0],
    "current": _current,
}
