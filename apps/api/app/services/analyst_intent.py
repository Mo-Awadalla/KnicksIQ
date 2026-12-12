"""Separate questions asking for a number from questions testing a basketball idea."""

from __future__ import annotations

import re
from typing import Literal

from app.services.query_operations import names_three_point_attempt_share, normalize_text
from app.services.query_resolution import ResolvedQuery

_TAKE = re.compile(
    r"\b(?:your|my|a|an|one) (?:[a-z]+ ){0,2}(?:take|opinion|verdict)\b"
    r"|\b(?:give|tell|offer) me (?:a |an |one )?take\b"
)
_CHANGE = re.compile(
    r"\b(?:chang(?:e|ed|es|ing)|shift(?:ed|s)?|improv(?:e|ed|ement)|declin(?:e|ed)|"
    r"drop(?:ped)?|fall off|fell|jump(?:ed)?|rise|rose|increase[ds]?|decrease[ds]?|"
    r"hides?|mask(?:s|ed)?|different|trend|playing time|(?:fewer|more|less) minutes)\b"
)
_SHOT_MIX = re.compile(r"\bshot (?:mix|selection|diet|profile|distribution)\b")
_FREQUENCY = re.compile(r"\b(?:more|fewer|less|often|frequency|volume|attempts?)\b")
_THREES = re.compile(r"\b(?:threes|from (?:three|deep)|three point attempts?|3pa)\b")
_ACCURACY = re.compile(r"\b(?:accuracy|percent(?:age)?|pct|made|makes?|better|worse)\b")


def asks_three_volume(q: str) -> bool:
    return bool(
        _SHOT_MIX.search(q)
        or (_THREES.search(q) and _FREQUENCY.search(q) and not _ACCURACY.search(q))
    )


def compares_results(q: str) -> bool:
    return bool(
        re.search(r"\b(?:wins?|won)\b", q)
        and re.search(r"\b(?:loss(?:es)?|lost|lose)\b", q)
        or re.search(
            r"\b(?:more|less|fewer|higher|lower)\b.*\bwhen (?:the knicks|they|new york) "
            r"(?:win|lose|won|lost)\b",
            q,
        )
        and not re.search(r"\b(?:only in|exclusively|than against)\b", q)
    )


def change_after_break(q: str) -> bool:
    return bool(
        re.search(r"\bafter (?:the )?(?:all star(?: break)?|break)\b", q) and _CHANGE.search(q)
    )


def entry_mode(question: str, scope: ResolvedQuery) -> Literal["lookup", "investigate", "take"]:
    q = normalize_text(question)
    discovery = bool(
        re.search(
            r"\b(?:interesting|surprising|unusual) (?:stats?|statistics|facts?)\b"
            r"|\b(?:something|anything) (?:interesting|less obvious)\b",
            q,
        )
    )
    if not (
        scope.player_ids
        or re.search(r"\b(?:knicks|nyk)\b", q)
        or (discovery and not re.search(r"\babout\b", q))
    ):
        return "lookup"
    if _TAKE.search(q):
        return "take"
    if (
        scope.metric
        and scope.comparison is None
        and (scope.relative_game_count == 1 or len(scope.game_ids) == 1)
    ):
        return "lookup"
    if (
        discovery
        or compares_results(q)
        or change_after_break(q)
        or re.search(r"\binvestigate\b|\bwhat (?:has )?changed\b", q)
    ):
        return "investigate"
    if scope.stat and not (scope.stat == "three_point_percentage" and asks_three_volume(q)):
        return "lookup"
    comparison = (
        scope.comparison
        or compares_results(q)
        or re.search(r"\b(?:compar\w*|versus|vs|before|after|first|last|since|than)\b", q)
    )
    if comparison and (
        _CHANGE.search(q) or asks_three_volume(q) or names_three_point_attempt_share(q)
    ):
        return "investigate"
    if re.search(r"\bhow (?:has|have|did)\b.*\bchange[ds]?\b", q):
        return "investigate"
    return "lookup"
