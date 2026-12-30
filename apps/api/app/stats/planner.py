"""Ask the model what to count. It returns a plan or says why there is none, never a number."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from keyword import iskeyword
from typing import Any, Literal

from pydantic import ValidationError

from app.stats.archive import Archive
from app.stats.expressions import PlanError
from app.stats.instructions import instructions
from app.stats.named import absent, overlooked
from app.stats.plan import Plan, Result, dump, run

ATTEMPTS = 3
_RETRY = "Return one different, simpler plan."
MAX_REPLY_CHARS = 400
Ask = Callable[[list[dict[str, str]]], Awaitable[str]]


@dataclass(frozen=True)
class Asked:
    """An earlier message and the plan that answered it, if any."""

    message: str
    plan: Plan | None = None
    reply: str = ""


@dataclass(frozen=True)
class Outcome:
    kind: Literal["found", "ask", "cannot", "none", "failed"]
    plan: Plan | None = None
    result: Result | None = None
    message: str = ""
    calls: int = 0


def _read(raw: str) -> dict[str, Any]:
    text = re.sub(r"^\s*```(?:json)?|```\s*$", "", raw.strip())
    start, end = text.find("{"), text.rfind("}")
    try:
        value = json.loads(text[start : end + 1])
    except ValueError as exc:
        raise PlanError("That was not one JSON object") from exc
    if not isinstance(value, dict):
        raise PlanError("That was not one JSON object")
    queries = value.get("queries")
    ids = [q.get("id") for q in queries if isinstance(q, dict)] if isinstance(queries, list) else []
    # "with" and "without" are natural names, but an expression can't start with a reserved word.
    if taken := [name for name in ids if isinstance(name, str) and iskeyword(name)]:
        words = "|".join(taken)
        text = re.sub(rf"\b({words})\.(?=\w)", r"\1_.", json.dumps(value))
        text = re.sub(rf'("(?:id|rows)": ")({words})"', r'\1\2_"', text)
        return json.loads(text)
    return value


def _doubt(found: Outcome, archive: Archive, message: str) -> str:
    """Reasons a plan that ran may still not be what the fan asked. Worth one second look."""
    assert found.plan and found.result
    if names := overlooked(found.plan, archive, message):
        return f"It ran, but the fan named {', '.join(names)} and the plan never uses that."
    tables = found.result.tables
    searched = [tables[query.id] for query in found.plan.queries if query.rows == "plays"]
    if (
        searched
        and not found.plan.exact
        and all(table.day or not table.counted for table in searched)
    ):
        return (
            "It ran, but it searches one game's plays by hand, which miscounts who scored when. "
            'Return the query that finds the game with "story" and an "exact" part for each thing '
            "he asked (run, ties, leads, closest, biggest, free_throws, scorers, shots), and no "
            "plays query for those. Keep this plan only for what exact can't count: "
            "rebounds, turnovers, fouls, dunks, or whose miss or pass led to a basket."
        )
    for query in found.plan.queries:
        if query.where and not found.result.tables[query.id].counted:
            days = [
                game["date"]
                for name in query.season or [archive.current]
                for game in archive.seasons[name].team_games
            ]
            span = f" That season runs {min(days)} to {max(days)}." if days else ""
            rules = f"{query.id}'s conditions: {query.where}"
            return f"It ran, but nothing matched all of {rules}.{span} {found.message}"
    return ""


def _problems(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(map(str, error['loc']))}: {error['msg']}" for error in exc.errors()[:4]
    )


async def investigate(
    ask: Ask, archive: Archive, message: str, history: Sequence[Asked] = ()
) -> Outcome:
    """One plan, repaired only when it cannot run. Each repair names the exact problem."""
    messages = [{"role": "system", "content": instructions(archive)}]
    said = ""
    for past in history:
        messages.append({"role": "user", "content": said + past.message})
        content = dump(past.plan) if past.plan else json.dumps({"none": True})
        messages.append({"role": "assistant", "content": content})
        # What he was told settles who "he" or "those" are.
        said = f"[He was answered: {past.reply[:MAX_REPLY_CHARS]}]\n" if past.reply else ""
    messages.append({"role": "user", "content": said + message})
    problem = ""
    settled: Outcome | None = None
    for attempt in range(1, ATTEMPTS + 1):
        raw = await ask(messages)
        try:
            value = _read(raw)
            if settled and "queries" not in value:
                return settled
            for kind in ("ask", "cannot"):
                if isinstance(value.get(kind), str):
                    return Outcome(kind, message=value[kind], calls=attempt)
            if value.get("none"):
                return Outcome("none", calls=attempt)
            plan = Plan.model_validate(value)
            result = run(plan, archive, partial=attempt == ATTEMPTS)
            found = Outcome("found", plan, result, absent(plan, archive), attempt)
            if settled or not (problem := _doubt(found, archive, message)):
                return found
            settled = found
            problem += " Fix it, or return the same plan if it is right."
        except ValidationError as exc:
            problem = f"That plan failed. {_problems(exc)}. {_RETRY}"
        except PlanError as exc:
            problem = f"That plan failed. {exc}. {_RETRY}"
        messages += [
            {"role": "assistant", "content": raw},
            {"role": "user", "content": problem},
        ]
    return settled or Outcome("failed", message=problem, calls=ATTEMPTS)
