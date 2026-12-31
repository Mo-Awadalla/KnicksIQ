"""Expressions over archive rows: a closed subset of Python syntax, never executed as code.

Unknown is not zero. A missing value stays None through arithmetic and comparisons, and a
filter keeps a row only when its condition is known to be true.
"""

from __future__ import annotations

import ast
import copy
import math
import operator
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from basketball_core.analytics.calculations import true_shooting_attempts

from app.stats.notation import Tidy
from app.stats.summaries import REDUCERS, correlation, known, longest, ratio, total

Row = Mapping[str, Any]
RowValue = Callable[[Row], Any]
GroupValue = Callable[[Sequence[Row]], Any]
MAX_EXPRESSION_CHARS = 400


class PlanError(ValueError):
    """A plan the author can correct. The message is written for the author."""


_ARITHMETIC: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: lambda a, b: a / b if b else None,
}
_COMPARE: dict[type[ast.cmpop], Callable[[Any, Any], bool]] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}


_NOBODY = (None, "")


def _comparable(a: Any, b: Any) -> bool:
    """A date tested against a list of numbers is a mistake, not a "no"."""
    others = b if isinstance(b, list | set) else [b]
    # Text containment, and an empty list, have nothing to contradict.
    return not others or any(isinstance(a, str) is isinstance(other, str) for other in others)


_PER_36 = 36.0
_SHOOTING = ("ts", "efg", "opp_ts", "opp_efg")
_PERCENTS = frozenset({"pct", "share", *_SHOOTING})
AGGREGATES = frozenset(
    {*REDUCERS, "count", "pct", "per36", *_SHOOTING, "corr", "longest_from", "longest_to"}
    | {"total", "share"}
)
# These add every row up, so a fact about the game must not be added once per player.
_ADDITIVE = frozenset({"sum", "avg", "count", "median", "stdev", "corr", "total"})
_ROW_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "abs": lambda v: None if v is None else abs(v),
    "has": lambda text, word: None if text is None else str(word).lower() in text.lower(),
}


@dataclass
class Scope:
    """Names an expression may use, plus how text literals resolve for each field."""

    fields: frozenset[str]
    references: Mapping[str, Mapping[str, list[Any]]] = field(default_factory=dict)
    resolve: Callable[[str, str], str] = lambda _field, value: value
    # Fields that describe the whole game and so repeat on each of its rows.
    shared: frozenset[str] = frozenset()
    # Every row that passed the filters, before grouping.
    everything: Sequence[Row] = ()
    used: set[str] = field(default_factory=set)


def parse(text: str) -> ast.expr:
    if len(text) > MAX_EXPRESSION_CHARS:
        raise PlanError(f"Expression is longer than {MAX_EXPRESSION_CHARS} characters")
    try:
        tree = ast.parse(re.sub(r"\bnull\b", "None", text.strip()), mode="eval")
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        raise PlanError(f"Cannot read expression: {text!r}") from exc
    return Tidy(_PERCENTS).visit(tree).body


def aggregates(node: ast.AST) -> bool:
    return any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in AGGREGATES
        for n in ast.walk(node)
    )


def _reference(node: ast.Attribute, scope: Scope) -> list[Any]:
    if not isinstance(node.value, ast.Name) or node.value.id not in scope.references:
        known = ", ".join(scope.references) or "none yet"
        raise PlanError(f"{ast.unparse(node)} is not an earlier query's column (queries: {known})")
    columns = scope.references[node.value.id]
    if node.attr not in columns:
        raise PlanError(f"{node.value.id} has no column {node.attr}; it has {', '.join(columns)}")
    return columns[node.attr]


def _constant(node: ast.expr, scope: Scope, name: str | None) -> Any:
    """A literal, or a list of them, with player and team names resolved."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str | int | float | bool):
        if isinstance(node.value, str) and name:
            return scope.resolve(name, node.value)
        return node.value
    if isinstance(node, ast.List | ast.Tuple | ast.Set):
        return [_constant(item, scope, name) for item in node.elts]
    raise PlanError(f"Expected a value, got {ast.unparse(node)}")


def _literal(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant | ast.List | ast.Tuple | ast.Set)


def _doubled(node: ast.BinOp) -> bool:
    sides = (node.left, node.right)
    return any(isinstance(n, ast.Constant) and n.value == 100 for n in sides) and any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _PERCENTS
        for n in sides
    )


class _Compiler:
    """Shared operators. Subclasses decide what a bare name or a call means."""

    def __init__(self, scope: Scope):
        self.scope = scope

    def name(self, node: ast.Name) -> Callable[[Any], Any]:
        raise NotImplementedError

    def call(self, node: ast.Call, function: str) -> Callable[[Any], Any]:
        raise NotImplementedError

    def build(self, node: ast.expr) -> Callable[[Any], Any]:
        match node:
            case ast.Constant():
                value = _constant(node, self.scope, None)
                return lambda _: value
            case ast.Name():
                return self.name(node)
            case ast.Attribute():
                values = _reference(node, self.scope)
                if not values:
                    raise PlanError(
                        f"{ast.unparse(node)} has no rows. To pick someone from a ranked query, "
                        "leave the limit off that query"
                    )
                if len(values) > 1:
                    raise PlanError(
                        f"{ast.unparse(node)} has {len(values)} rows, so it is not one number. "
                        "Limit or aggregate it first, or use it with 'in'."
                    )
                return lambda _: values[0]
            case ast.UnaryOp(op=ast.Not()):
                inner = self.build(node.operand)
                return lambda x: None if (v := inner(x)) is None else not v
            case ast.UnaryOp(op=ast.USub()):
                inner = self.build(node.operand)
                return lambda x: None if (v := inner(x)) is None else -v
            case ast.BoolOp():
                parts = [self.build(value) for value in node.values]
                # Known results win over unknown ones: False and None is False.
                decisive = isinstance(node.op, ast.Or)

                def combine(x: Any) -> bool | None:
                    unknown = False
                    for part in parts:
                        value = part(x)
                        if value is None:
                            unknown = True
                        elif bool(value) is decisive:
                            return decisive
                    return None if unknown else not decisive

                return combine
            case ast.BinOp(op=ast.Mult()) if _doubled(node):
                raise PlanError("pct(), share(), ts() and efg() are already out of 100")
            case ast.BinOp() if type(node.op) in _ARITHMETIC:
                apply = _ARITHMETIC[type(node.op)]
                left, right = self.build(node.left), self.build(node.right)
                return lambda x: None if None in (a := (left(x), right(x))) else apply(*a)
            case ast.Compare():
                return self.compare(node)
            case ast.IfExp():
                test, yes, no = (self.build(n) for n in (node.test, node.body, node.orelse))
                return lambda x: None if (v := test(x)) is None else yes(x) if v else no(x)
            case ast.Call(func=ast.Name(id=function)):
                return self.call(node, function)
        raise PlanError(f"Not allowed here: {ast.unparse(node)}")

    def operand(self, node: ast.expr, other: ast.expr, member: bool) -> Callable[[Any], Any]:
        if member and isinstance(node, ast.Attribute):
            values = set(known(_reference(node, self.scope)))
            return lambda _: values
        if _literal(node):
            value = _constant(node, self.scope, other.id if isinstance(other, ast.Name) else None)
            return lambda _: value
        return self.build(node)

    def absent(self, node: ast.Compare) -> Callable[[Any], bool] | None:
        """`assist == None` asks whether a value was recorded, so it is never unknown."""
        right = node.comparators[0]
        if len(node.ops) != 1 or not isinstance(right, ast.Constant) or right.value not in _NOBODY:
            return None
        if not isinstance(op := node.ops[0], ast.Eq | ast.NotEq | ast.Is | ast.IsNot):
            return None
        value, wanted = self.build(node.left), isinstance(op, ast.Eq | ast.Is)
        return lambda x: (value(x) is None) is wanted

    def compare(self, node: ast.Compare) -> Callable[[Any], Any]:
        if absent := self.absent(node):
            return absent
        checks = []
        for left, op, right in zip(
            [node.left, *node.comparators], node.ops, node.comparators, strict=False
        ):
            if type(op) not in _COMPARE:
                raise PlanError(f"Not allowed here: {ast.unparse(node)}")
            member = isinstance(op, ast.In | ast.NotIn)
            checks.append(
                (
                    self.operand(left, right, False),
                    _COMPARE[type(op)],
                    self.operand(right, left, member),
                )
            )

        def holds(x: Any) -> bool | None:
            for left, apply, right in checks:
                a, b = left(x), right(x)
                if a is None or b is None:
                    return None
                if not _comparable(a, b):
                    raise PlanError(f"{ast.unparse(node)} compares different kinds of value")
                try:
                    if not apply(a, b):
                        return False
                except TypeError as exc:
                    raise PlanError(f"Cannot compare values in {ast.unparse(node)}") from exc
            return True

        return holds


class _RowCompiler(_Compiler):
    # Inside sum(...) each row stands alone, so another summary there has no rows to read.
    inside = False

    def name(self, node: ast.Name) -> RowValue:
        key = node.id
        if key not in self.scope.fields:
            if key in self.scope.references:
                raise PlanError(f"{key} is a whole query. Name its column, such as {key}.x")
            known = ", ".join(sorted(self.scope.fields)) or "none"
            raise PlanError(f"Unknown field {key}. These rows have: {known}")
        self.scope.used.add(key)
        return lambda row: row.get(key)

    def call(self, node: ast.Call, function: str) -> RowValue:
        if function in AGGREGATES:
            if self.inside:
                raise PlanError(
                    f"{ast.unparse(node)} is already a summary. Use it on its own, with group for "
                    "one value per game or player"
                )
            return self.summary(node, function)
        if function not in _ROW_FUNCTIONS:
            raise PlanError(f"Unknown function {function}")
        apply = _ROW_FUNCTIONS[function]
        arguments = [self.build(arg) for arg in node.args]
        try:
            return lambda row: apply(*(arg(row) for arg in arguments))
        except TypeError as exc:
            raise PlanError(f"Wrong arguments for {function}()") from exc

    def summary(self, node: ast.Call, function: str) -> RowValue:
        """One value for all the rows, so a row can be compared with them."""
        columns = [n for n in ast.walk(node) if isinstance(n, ast.Attribute)]
        if columns:
            # count(a.date), max(a.points): the rows are the earlier query's.
            names = [f"_{i}" for i in range(len(columns))]
            values = [_reference(column, self.scope) for column in columns]
            if len({len(v) for v in values}) > 1:
                raise PlanError(f"{ast.unparse(node)} mixes queries with different rows")
            swap = {id(c): ast.Name(id=n) for c, n in zip(columns, names, strict=True)}
            node = _Replace(swap).visit(copy.deepcopy(node, {id(c): c for c in columns}))
            rows = [dict(zip(names, row, strict=True)) for row in zip(*values, strict=True)]
            scope = Scope(frozenset(names), everything=rows)
        else:
            rows, scope = self.scope.everything, self.scope
        if not columns and not scope.fields:
            raise PlanError(f"{ast.unparse(node)} needs a query's column, such as count(a.date)")
        if function == "count" and columns and isinstance(node.args[0], ast.Name):
            # count(a.date) counts rows. count(a.won) counts the true ones.
            key = node.args[0].id
            if not any(isinstance(row[key], bool) for row in rows):
                node.args = node.args[1:]
            elif len(node.args) > 1:
                node.args = [ast.BoolOp(op=ast.And(), values=node.args)]
        value = _GroupCompiler(scope).build(node)(rows)
        return lambda _: value


class _Replace(ast.NodeTransformer):
    def __init__(self, swap: Mapping[int, ast.expr]):
        self.swap = swap

    def visit(self, node: ast.AST) -> Any:
        return self.swap.get(id(node)) or self.generic_visit(node)


# How many row values each aggregate reads. One more argument is always a condition.
_ARITY = {"count": 0, "pct": 2, "corr": 2, **dict.fromkeys(_SHOOTING, 0)}


class _GroupCompiler(_Compiler):
    def name(self, node: ast.Name) -> GroupValue:
        read = _RowCompiler(self.scope).name(node)

        def shared(rows: Sequence[Row]) -> Any:
            values = {read(row) for row in rows}
            if len(values) > 1:
                raise PlanError(
                    f"{node.id} differs between the rows. Group by it, use sum(), avg() or max(), "
                    "or use order and limit to find one row"
                )
            return values.pop() if values else None

        return shared

    def call(self, node: ast.Call, function: str) -> GroupValue:
        if function in _ROW_FUNCTIONS:
            apply = _ROW_FUNCTIONS[function]
            inner = [self.build(arg) for arg in node.args]
            return lambda rows: apply(*(arg(rows) for arg in inner))
        if function not in AGGREGATES:
            raise PlanError(f"Unknown function {function}")
        arity = _ARITY.get(function, 1)
        if node.keywords or not arity <= len(node.args) <= arity + 1:
            raise PlanError(f"{function}() takes {arity} value(s) and an optional condition")
        rows_only = _RowCompiler(self.scope)
        rows_only.inside = True
        reads = [rows_only.build(arg) for arg in node.args]
        condition = reads.pop() if len(reads) > arity else None

        named = {n.id for arg in node.args for n in ast.walk(arg) if isinstance(n, ast.Name)}
        repeated = function in _ADDITIVE and named and named <= self.scope.shared

        def picked(rows: Sequence[Row]) -> Sequence[Row]:
            kept = [row for row in rows if condition(row)] if condition else rows
            if repeated and len({row["date"] for row in kept}) < len(kept):
                raise PlanError(
                    f"{ast.unparse(node)} would count a game once per row. Use rows team_games, "
                    "share(), or distinct(date, condition)"
                )
            return kept

        if function in REDUCERS:
            reduce = REDUCERS[function]
            return lambda rows: reduce([reads[0](row) for row in picked(rows)])
        if function == "share":
            names = {n.id for n in ast.walk(node.args[0]) if isinstance(n, ast.Name)}
            if len(names) != 1 or not {f"team_{n}" for n in names} <= self.scope.fields:
                raise PlanError("share(x) needs one box score field of player_games")
            named = names
        return self.special(function, reads, picked, named)

    def special(
        self,
        function: str,
        reads: list[RowValue],
        picked: Callable[[Sequence[Row]], Sequence[Row]],
        named: set[str],
    ) -> GroupValue:
        def everything() -> Sequence[Row]:
            return picked(self.scope.everything)

        def column(rows: Sequence[Row], read: RowValue) -> Any:
            return total([read(row) for row in rows])

        side = "opp_" if function.startswith("opp_") else ""

        def field_total(rows: Sequence[Row], key: str) -> Any:
            key = side + key
            if key not in self.scope.fields:
                raise PlanError(f"{function}() needs {key}, which these rows do not have")
            return total([row[key] for row in rows])

        def shooting(rows: Sequence[Row]) -> float | None:
            attempts, line = field_total(rows, "fga"), field_total(rows, "fta")
            if attempts is None or line is None:
                return None
            return ratio(field_total(rows, "points"), true_shooting_attempts(attempts, line), 100)

        def effective(rows: Sequence[Row]) -> float | None:
            made, threes = field_total(rows, "fgm"), field_total(rows, "threes")
            if made is None or threes is None:
                return None
            return ratio(made + 0.5 * threes, field_total(rows, "fga"), 100)

        def of_team(rows: Sequence[Row]) -> float | None:
            """A player's part of his team's total, over the games these rows cover."""
            [field_name] = named
            whole = {row["date"]: row.get(f"team_{field_name}") for row in rows}
            return ratio(column(rows, reads[0]), total(list(whole.values())), 100)

        def edge(rows: Sequence[Row], end: bool) -> Any:
            length, start = longest([reads[0](row) for row in rows])
            return rows[start + (length - 1 if end else 0)]["date"] if length else None

        table: dict[str, GroupValue] = {
            "count": len,
            "total": lambda _: column(everything(), reads[0]),
            "share": of_team,
            "pct": lambda rows: ratio(column(rows, reads[0]), column(rows, reads[1]), 100),
            "per36": lambda rows: ratio(
                column(rows, reads[0]), field_total(rows, "minutes"), _PER_36
            ),
            f"{side}ts": shooting,
            f"{side}efg": effective,
            "corr": lambda rows: correlation(*([read(row) for row in rows] for read in reads)),
            "longest_from": lambda rows: edge(rows, False),
            "longest_to": lambda rows: edge(rows, True),
        }
        apply = table[function]
        return lambda rows: apply(picked(rows))


def row_value(text: str, scope: Scope) -> RowValue:
    return _RowCompiler(scope).build(parse(text))


def result_value(text: str, scope: Scope) -> Any:
    """A figure for the answer. A bare column may be a list; arithmetic still needs one row."""
    node = parse(text)
    if isinstance(node, ast.Attribute):
        values = _reference(node, scope)
        return values[0] if len(values) == 1 else values
    return _RowCompiler(scope).build(node)


def group_value(text: str, scope: Scope) -> GroupValue:
    return _GroupCompiler(scope).build(parse(text))


def finite(value: Any) -> Any:
    """Infinite and undefined floats are unknown, not answers."""
    return None if isinstance(value, float) and not math.isfinite(value) else value
