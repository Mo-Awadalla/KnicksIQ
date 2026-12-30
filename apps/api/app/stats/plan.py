"""A calculation plan: a few composable queries over archive rows, then arithmetic on them.

The plan's author chooses what to count. This module does the counting, and reports the games
behind every table so a reader can see what was counted.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.stats.expressions import (
    PlanError,
    Row,
    Scope,
    aggregates,
    finite,
    group_value,
    parse,
    result_value,
    row_value,
)

MAX_TIES = 8
Phase = Literal["regular", "playoffs", "combined"]
# Every ordered query says where each row finished. Equal values share a place.
PLACE = "place"
SOURCES = ("player_games", "team_games", "plays", "league_games")
_NO_VERDICT = "The verdict must be a true or false comparison"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Take(_Strict):
    """A run of consecutive games, counted per player when the rows are players."""

    first: int | None = Field(default=None, ge=1)
    last: int | None = Field(default=None, ge=1)
    skip: int = Field(default=0, ge=0)

    def __call__(self, rows: Sequence[Row]) -> Sequence[Row]:
        if self.last:
            end = len(rows) - self.skip
            return rows[max(0, end - self.last) : max(0, end)]
        return rows[self.skip : self.skip + self.first if self.first else None]


def _many(value: Any) -> Any:
    return (value,) if isinstance(value, str) else () if value is None else value


class Query(_Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,23}$")
    rows: str
    season: tuple[str, ...] = ()
    phase: Phase = "regular"
    side: str | None = None
    where: tuple[str, ...] = ()
    take: Take | None = None
    group: tuple[str, ...] = ()
    select: dict[str, str] = Field(min_length=1, max_length=20)
    having: tuple[str, ...] = ()
    order: tuple[str, ...] = ()
    limit: int | None = Field(default=None, ge=1)

    lists = field_validator("season", "where", "group", "having", "order", mode="before")(_many)


class Exact(_Strict):
    """One thing about a game's course that code can answer outright, over all or part of it."""

    about: Literal["run", "ties", "leads", "closest", "biggest", "free_throws", "scorers", "shots"]
    team: Literal["us", "them"] | None = None
    player: str | None = None
    # Fifth is the first overtime.
    quarters: tuple[int, ...] = ()
    # Clock left in the quarter, "2:30", or a score the game reached, "97-83".
    after: str | None = Field(default=None, pattern=r"^\d{1,2}:\d\d$")
    before: str | None = Field(default=None, pattern=r"^\d{1,2}:\d\d$")
    after_score: str | None = Field(default=None, pattern=r"^\d{1,3}-\d{1,3}$")
    before_score: str | None = Field(default=None, pattern=r"^\d{1,3}-\d{1,3}$")
    which: Literal["biggest", "first", "last", "all"] = "biggest"
    # "The 11-0 run" is 11.
    points: int | None = Field(default=None, ge=1)
    threes: bool = False


class Plan(_Strict):
    want: str = Field(default="", max_length=400)
    # The statement the verdict tests, in words, so true and false cannot swap places.
    claim: str = Field(default="", max_length=300)
    queries: tuple[Query, ...] = Field(min_length=1, max_length=6)
    answer: dict[str, str] = Field(default_factory=dict, max_length=20)
    verdict: str | None = None
    # He also wants a view, not only the figures.
    opinion: bool = False
    # He wants to hear how the game the first query finds went, or one part of it.
    story: Literal["game", "q1", "q2", "q3", "q4", "ot", "end"] | None = None
    # The parts of his question about that game that code can answer outright.
    exact: tuple[Exact, ...] = Field(default=(), max_length=3)

    @model_validator(mode="after")
    def _story_has_a_game(self) -> Plan:
        first = self.queries[0]
        if self.exact and not self.story:
            raise ValueError("exact needs a story")
        if self.story and (first.rows != "team_games" or first.select.get("date") != "date"):
            raise ValueError("A story needs its first query to be team_games selecting date")
        return self


def dump(plan: Plan) -> str:
    return plan.model_dump_json(exclude_defaults=True, exclude_none=True)


@dataclass
class Table:
    columns: tuple[str, ...]
    rows: list[Row]
    # Archive rows and games that survived the filters, before any limit.
    counted: int = 0
    games: int = 0
    # The day it all came from, when that is a single game.
    day: str | None = None
    # Output rows before any limit, so a short list is never mistaken for all there is.
    ranked: int = 0
    notes: list[str] = field(default_factory=list)

    def values(self) -> dict[str, list[Any]]:
        return {name: [row[name] for row in self.rows] for name in self.columns}


@dataclass
class Result:
    tables: dict[str, Table]
    answer: dict[str, Any]
    verdict: bool | None


class Archive(Protocol):
    """Published rows. Every source is chronological."""

    current: str

    def rows(self, source: str, season: str, phase: Phase, side: str) -> Sequence[Row]: ...

    def fields(self, source: str) -> frozenset[str]: ...

    def opposing(self, conditions: Sequence[str], seasons: Sequence[str]) -> bool: ...

    def shared(self, source: str) -> frozenset[str]: ...

    def missing(self, source: str, season: str, phase: Phase) -> str | None: ...

    def resolver(self, seasons: Iterable[str], side: str) -> Callable[[str, str], str]: ...


def _true(rows: Iterable[Row], conditions: Sequence[Callable[[Row], Any]]) -> list[Row]:
    return [row for row in rows if all(condition(row) for condition in conditions)]


def _unknown(rows: Sequence[Row], used: set[str]) -> list[str]:
    """A field the archive lacks for some games must not pass for a zero."""
    notes = []
    for name in sorted(used):
        games = {row["date"] for row in rows if row.get(name) is None and "date" in row}
        if games:
            notes.append(f"{name} is not recorded for {len(games)} of these games")
    return notes


def _direction(item: str) -> tuple[str, bool]:
    """ "-x" and "x desc" both mean largest first."""
    text = item.strip()
    reverse = text.startswith("-")
    text = text.removeprefix("-")
    head, _, tail = text.rpartition(" ")
    if tail.lower() in {"asc", "desc"}:
        return head, reverse or tail.lower() == "desc"
    return text, reverse


def _ordered(rows: list[Row], order: Sequence[tuple[str, bool]], scope: Scope) -> list[Row]:
    values = []
    for text, reverse in reversed(order):
        value = row_value(text, scope)
        known = [row for row in rows if value(row) is not None]
        known.sort(key=value, reverse=reverse)
        rows = known + [row for row in rows if value(row) is None]
        values.append(value)
    placed: list[Row] = []
    for i, row in enumerate(rows, 1):
        key = [value(row) for value in values]
        tied = placed and [value(placed[-1]) for value in values] == key
        placed.append({**row, PLACE: placed[-1][PLACE] if tied else i})
    return placed


def _limited(rows: list[Row], query: Query) -> tuple[list[Row], list[str]]:
    limit = query.limit
    if limit is None or len(rows) <= limit:
        return rows, []
    end = limit
    if query.order:
        # A tie for the last place is part of the answer.
        edge = rows[limit - 1][PLACE]
        while end < min(len(rows), limit + MAX_TIES) and rows[end][PLACE] == edge:
            end += 1
    return rows[:end], [f"{end - limit} more tied for the last place"] if end > limit else []


def _source(
    query: Query, tables: Mapping[str, Table], archive: Archive
) -> tuple[Sequence[Row], frozenset[str], Callable[[str, str], str], list[str]]:
    if query.rows in tables:
        table = tables[query.rows]
        return table.rows, frozenset(table.columns), archive.resolver((), "all"), []
    if query.rows not in SOURCES:
        raise PlanError(f"rows must be one of {', '.join(SOURCES)} or an earlier query's id")
    seasons = query.season or (archive.current,)
    side = query.side or ("all" if archive.opposing(query.where, seasons) else "NYK")
    rows: list[Row] = []
    notes = []
    for season in sorted(seasons):
        rows.extend(archive.rows(query.rows, season, query.phase, side))
        if note := archive.missing(query.rows, season, query.phase):
            notes.append(note)
    return rows, archive.fields(query.rows), archive.resolver(seasons, side), notes


def _refuse_running_totals(query: Query) -> None:
    """Adding up the score after each play gives a number that means nothing."""
    for text in [*query.select.values(), *query.having, *query.order]:
        for node in ast.walk(parse(_direction(text)[0])):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            if node.func.id in {"sum", "avg", "median", "total"} and node.args:
                names = {n.id for n in ast.walk(node.args[0]) if isinstance(n, ast.Name)}
                if names & {"us", "them", "lead", "lead_before"}:
                    raise PlanError(
                        "us, them and lead are the running score, so they can't be added up or "
                        "averaged over plays. How the team did in a player's minutes is only in "
                        "player_games plus_minus"
                    )


def _rates_by_row(texts: Sequence[str]) -> bool:
    """Plain columns beside shooting rates, and no other summary."""
    summaries = [text for text in texts if aggregates(parse(text))]
    plain = len(summaries) < len(texts)
    return plain and bool(summaries) and all(_RATE.fullmatch(t.strip()) for t in summaries)


def _execute(query: Query, tables: Mapping[str, Table], archive: Archive) -> Table:
    if query.rows == "plays":
        _refuse_running_totals(query)
    source, fields, resolve, notes = _source(query, tables, archive)
    shared = archive.shared(query.rows) if query.rows in SOURCES else frozenset()
    references = {key: table.values() for key, table in tables.items()}
    scope = Scope(fields, references, resolve, shared, source)
    if overlap := set(query.group) & set(query.select):
        # Repeating a group key is harmless when it is just that key.
        if any(query.select[name].strip() != name for name in overlap):
            raise PlanError(f"{', '.join(sorted(overlap))} is already a group key")
    kept = list(source)
    for condition in query.where:
        # A condition such as "clock == min(clock)" looks at the rows still in play.
        scope.everything = kept
        kept = _true(kept, [row_value(condition, scope)])
    if query.take:
        by_player: dict[Any, list[Row]] = {}
        for row in kept:
            by_player.setdefault(row.get("player"), []).append(row)
        kept = [row for rows in by_player.values() for row in query.take(rows)]
        kept.sort(key=lambda row: row["date"])
    scope.everything = kept
    select = {name: text for name, text in query.select.items() if name not in query.group}
    # Filtering or sorting by a calculation is the same as selecting it first.
    hidden: dict[str, str] = {}

    def column(text: str) -> str:
        if not aggregates(parse(text)):
            return text
        name = f"_by{len(hidden)}"
        hidden[name] = text
        return name

    conditions = [column(text) for text in query.having]
    summarized = bool(query.group) or any(aggregates(parse(text)) for text in select.values())
    # "date, ts()" with no group means the rate in each game, not over all of them.
    each = not query.group and _rates_by_row(list(select.values()))
    # One summary row has nothing to order.
    ranked = query.order if query.group or each or not summarized else ()
    order = [(column(text), reverse) for text, reverse in map(_direction, ranked)]
    shown = (*query.group, *select)
    select |= hidden
    out: list[Row] = []
    if summarized:
        for name in query.group:
            if name not in fields:
                raise PlanError(f"Unknown field {name}")
        groups: dict[tuple[Any, ...], list[Row]] = {} if query.group else {(): []}
        if each:
            groups = {(place,): [row] for place, row in enumerate(kept)}
        for row in [] if each else kept:
            groups.setdefault(tuple(row[name] for name in query.group), []).append(row)
        columns = {name: group_value(text, scope) for name, text in select.items()}
        for key, rows in groups.items():
            made = {} if each else dict(zip(query.group, key, strict=True))
            made.update({name: finite(value(rows)) for name, value in columns.items()})
            out.append(made)
    else:
        columns = {name: row_value(text, scope) for name, text in select.items()}
        out = [{name: finite(value(row)) for name, value in columns.items()} for row in kept]
    notes += _unknown(kept, scope.used)
    output = Scope(frozenset([*shown, *hidden]), references, resolve, everything=out)
    out = _true(out, [row_value(condition, output) for condition in conditions])
    if order:
        out = _ordered(out, order, output)
        shown = (*shown, PLACE)
    ranked = len(out)
    out, limited = _limited(out, query)
    out = [{name: row[name] for name in shown} for row in out]
    days = {row["date"] for row in kept if "date" in row}
    day = days.pop() if (games := len(days)) == 1 else None
    return Table(shown, out, len(kept), games, day, ranked, notes + limited)


_RATE = re.compile(r"(?:opp_)?(?:ts|efg)\(\)")
_RECORD_GAP = re.compile(r"(\w+)\.\w*wins\w* - \1\.\w*losses\w*")


def _summary(
    plan: Plan, tables: Mapping[str, Table], partial: bool
) -> tuple[dict[str, Any], bool | None]:
    references = {key: table.values() for key, table in tables.items()}
    answer: dict[str, Any] = {}
    # Later lines may reuse earlier ones by name.
    for name, text in plan.answer.items():
        if text.strip() in tables:
            continue
        if _RECORD_GAP.fullmatch(text.strip()):
            raise PlanError(f"answer {name}: a record is not wins minus losses. Give both columns")
        try:
            value = result_value(text, Scope(frozenset(answer), references))
            answer[name] = finite(value(answer) if callable(value) else value)
        except TypeError as exc:
            raise PlanError(f"answer {name}: values of different kinds") from exc
        except PlanError:
            if not partial:
                raise
    if not plan.verdict:
        return answer, None
    try:
        verdict = row_value(plan.verdict, Scope(frozenset(answer), references))(answer)
    except PlanError:
        if not partial:
            raise
        return answer, None
    if verdict is not None and not isinstance(verdict, bool):
        raise PlanError(_NO_VERDICT)
    return answer, verdict


_OPPONENTS = re.compile(r"\bopponent\s+(?:not\s+)?in\s+(\w+)\.")


def _refuse_circular_strength(query: Query, earlier: Mapping[str, Query]) -> None:
    """Beating the Knicks doesn't make a team good, so it can't define who the good teams are."""
    for name in _OPPONENTS.findall(" ".join([*query.where, *query.select.values()])):
        source = earlier.get(name)
        if source is None or source.rows != "team_games" or "opponent" not in source.group:
            continue
        rules = " ".join([*source.having, *source.order])
        if source.having and re.search(r"won|win|loss|margin", rules):
            raise PlanError(
                "A team can't be called good or bad by its games against the Knicks. Use "
                "league_games, or leave that part out where the season has none"
            )


def run(plan: Plan, archive: Archive, *, partial: bool = False) -> Result:
    """`partial` keeps correct tables when only a line summarizing them cannot be worked out."""
    tables: dict[str, Table] = {}
    for query in plan.queries:
        if query.id in tables or query.id in SOURCES:
            raise PlanError(f"Query id {query.id} is already taken")
        _refuse_circular_strength(query, {q.id: q for q in plan.queries})
        try:
            tables[query.id] = _execute(query, tables, archive)
        except PlanError as exc:
            raise PlanError(f"{query.id}: {exc}") from exc
        except (TypeError, KeyError, AttributeError) as exc:
            raise PlanError(f"{query.id}: values of different kinds cannot be combined") from exc
    try:
        return Result(tables, *_summary(plan, tables, partial))
    except TypeError as exc:
        raise PlanError("verdict: values of different kinds") from exc
