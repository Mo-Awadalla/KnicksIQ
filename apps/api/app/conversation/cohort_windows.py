"""Slice the requested unit in chronological order, before computing any averages."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.services.analyst_tools import AnalystTools
from app.services.query_comparison_windows import WINDOW_COUNT, window_count
from app.services.query_operations import normalize_text
from app.services.query_resolution import ResolvedQuery

_UNIT = r"(?:(?:regular season|home|road|away|team|knicks|playoff) )*(games?|appearances?)"
_LAST = re.compile(rf"\b(?:last|final|most recent) ({WINDOW_COUNT}) {_UNIT}\b")
_BEFORE = re.compile(
    rf"\b({WINDOW_COUNT}) {_UNIT} (?:right |immediately |just )?(?:before|prior to)\b"
)
_PREVIOUS = re.compile(rf"\b(?:previous|preceding|prior) ({WINDOW_COUNT})(?: {_UNIT}\b|$)")
_EXCLUDE = re.compile(
    r"\b(?:excluding|exclude|except|without|minus|leaving out|leave out|not counting|omit|skip) "
    r"(?:(?:the|his|their) )?(?:most recent|last|latest|newest)(?: (?:one|game|appearance))?\b"
)


def team_trend(question: str) -> str:
    """An unqualified team trend compares equal, adjacent stretches of games."""
    q = normalize_text(question)
    recent = _LAST.search(q)
    if not recent or not recent[2].startswith("game"):
        return question
    focus = re.fullmatch(
        r"(?:has|did|is|was) (?:our|the|(?:the )?knicks) (offense|defense) "
        r"(?:\w+ly )?(?:been |gotten |getting )?(?:better|worse|improved|declined) "
        r"(?:(?:over|in|for) )?(?:the )?",
        q[: recent.start()],
    )
    if not focus or not re.fullmatch(r"(?: or (?:do|am|did) i .*)?", q[recent.end() :]):
        return question
    stat = "points allowed" if focus[1] == "defense" else "points"
    return (
        f"Compare Knicks {stat} per game in the {recent[0]} with the preceding {recent[1]} games."
    )


def relative_request(q: str, saved: dict[str, Any]) -> bool:
    anchor = saved.get("scope", {})
    if not (
        _LAST.search(q)
        or anchor.get("relative_game_position") == "last"
        or saved.get("game_selection", {}).get("count")
    ):
        return False
    return bool(_BEFORE.search(q) or _PREVIOUS.search(q) or _EXCLUDE.search(q))


@dataclass(frozen=True)
class Window:
    count: int
    offset: int
    label: str

    def select(self, ids: list[int]) -> list[int]:
        end = max(0, len(ids) - self.offset)
        return ids[max(0, end - self.count) : end]


def relative_groups(
    tools: AnalystTools,
    q: str,
    scope: ResolvedQuery,
    prior: ResolvedQuery | None,
    memory: dict[str, Any],
) -> tuple[ResolvedQuery, dict[str, Any]] | None:
    recent = _LAST.search(q)
    before = _BEFORE.search(q) or _PREVIOUS.search(q)
    exclude = _EXCLUDE.search(q)
    if bool(before) == bool(exclude):
        return None
    if recent:
        count = window_count(recent[1])
        if not (scope.season_type or scope.date_start or scope.date_end):
            scope = scope.model_copy(update={"season_type": "regular"})
        offset = 0
        team_games = scope.team_game_window or bool(re.search(r"\b(?:knicks|team) games?\b", q))
        appearances = recent[2].startswith("appearance") or bool(
            scope.player_ids and not team_games
        )
    elif prior and (memory.get("count") or prior.relative_game_position == "last"):
        count = memory.get("count") or prior.relative_game_count
        offset = memory.get("offset", 0)
        scope = prior
        appearances = memory.get("appearances", prior.player_window)
    else:
        return None
    if not count or (appearances and len(scope.player_ids) != 1):
        return None
    unit = "appearances" if appearances else "games"
    windows = []
    if before:
        preceding = window_count(before[1])
        if not preceding or ((before[2] or "").startswith("appearance") and not appearances):
            return None
        if recent and (recent.start() < before.start() or re.search(r"\bcompare\b", q)):
            windows.append(Window(count, offset, f"last {count} {unit}"))
        windows.append(Window(preceding, offset + count, f"preceding {preceding} {unit}"))
    else:
        windows.append(Window(count - 1, offset + 1, f"last {count} {unit} excluding the latest"))
    # A resolved single game may itself be the relative window. Keep the explicit
    # opponent, venue, dates and phase, but do not restrict the earlier pool to it.
    base = scope.model_copy(
        update={"game_ids": [], "relative_game_count": None, "relative_game_position": None}
    )
    games = {
        g.id: g
        for g in tools.selected_games(base)
        if g.status == "final" and g.home_score != g.away_score
    }
    if appearances:
        played = {
            row.game_id
            for row, _ in tools.rows
            if row.player_id == scope.player_ids[0] and row.minutes > 0
        }
        ids = [gid for gid in games if gid in played]
    else:
        ids = list(games)
    groups = {}
    for window in windows:
        selected = window.select(ids)
        label = window.label
        if selected:
            label += f" ({games[selected[0]].game_date} to {games[selected[-1]].game_date})"
        groups[label] = selected
    last = windows[-1]
    return base, {
        "kind": "cohort",
        "groups": groups,
        "offset": last.offset,
        "count": last.count,
        "appearances": appearances,
    }
