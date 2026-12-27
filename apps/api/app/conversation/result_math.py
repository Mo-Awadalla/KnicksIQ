"""What to do with measured results, independent of which statistic is measured."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from app.conversation.measure_request import measures_in, supported
from app.conversation.scenario import lineup_choice
from app.services.query_operations import normalize_text


@dataclass(frozen=True)
class ResultOperation:
    kind: Literal["gap", "rank", "combine", "change"]
    lower: bool = False
    ordinal: int | None = None
    yes_no: bool = False
    decline: bool = False


# An ordered comparison of results is not a request to find the archive leader,
# filter games by a cutoff, or judge a player's impact.
_OTHER = re.compile(
    r"\b(?:think|should|would|could|will|take on|do you|explain|defend|scheme|"
    r"off the bench|starts?|per 36|record|streak|play by play|clutch|series|"
    r"all star|without|when|than \d{1,3}|(?:drop|dropped) \d+|"
    r"than (?:the )?(?:team|knicks|league) average)\b"
)
_FALL = re.compile(
    r"\b(?:fall(?:en|ing)?|fell|drop(?:ped|s)?|declin(?:e[ds]?|ing)|"
    r"decrease[ds]?|dip(?:ped)?|went down)\b"
)
_GAIN = re.compile(
    r"\b(?:rise|risen|rose|increase[ds]?|gain(?:ed)?|jump(?:ed)?|climb(?:ed)?|went up)\b"
)
_LESS = re.compile(r"\b(?:less|fewer|lower|smaller)\b")
_MORE = re.compile(r"\b(?:more|higher|larger|bigger|further|farther)\b")
_GAP = re.compile(r"\b(?:gap|difference|how (?:far apart|close)|by how much)\b")
_COMBINE = re.compile(r"\b(?:combined|combine|together|sum|altogether|add up)\b")
_ORDER = re.compile(
    r"\b(?:rank|order|sort|ascending|descending|(?:highest|lowest) to (?:highest|lowest))\b"
)
_ORDINAL = re.compile(
    r"\b(?:who(?: s| is| was| ranks?| came| finished)?|which (?:of )?\w+ (?:is|was|ranks?)|"
    r"in|the(?= \w+ (?:highest|lowest|most|fewest))) (?:in )?"
    r"(first|second|third|fourth|fifth|\d+(?:st|nd|rd|th))\b"
    r"(?! (?:quarter|half|round|period|game|appearance|unit|minute|chance|\d))"
)
_ORDINALS = ("first", "second", "third", "fourth", "fifth")
_QUESTION = re.compile(r"^(?:(?:and|so|but) )?(?:is|was|were|are|has|have|had|does|did|do)\b")
_SUBSET = re.compile(r"\b(?:or|and|among|between|these|those|them|the two|the three)\b")
_REFERENCE = re.compile(r"\b(?:it|them|their|the two|these|those|that|both|his|he)\b")
_EXTREME = re.compile(r"\b(?:highest|lowest|most|fewest|least)\b")
_BARE = re.compile(
    r"(?:what(?: s| is| was)? (?:the )?(?:gap|difference)|by how much|"
    r"(?:who|which)(?: one)? (?:is|was|has|had|went) (?:higher|lower|more|fewer|less)"
    r"(?: and by how much)?)"
)


def result_reference(q: str) -> bool:
    return bool(_REFERENCE.search(q) or not measures_in(q))


def subject_text(text: str, operation: ResultOperation | None) -> str:
    # Movement verbs (e.g. "fallen") can otherwise fuzzy-match a surname
    # in a team comparison. Keep every name, stat and population qualifier.
    if (
        operation
        and operation.kind == "change"
        and re.search(r"\b(?:knicks|nyk|we|team|our)\b", text, re.I)
    ):
        return _FALL.sub(" ", _GAIN.sub(" ", text))
    return text


def result_operation(question: str, *, has_comparison: bool = False) -> ResultOperation | None:
    q = normalize_text(question)
    if not supported(q) or _OTHER.search(q) or lineup_choice(q):
        return None
    lower = bool(_LESS.search(q))
    relative = bool(lower or _MORE.search(q))
    decline = bool(_FALL.search(q))
    change = bool(
        decline or _GAIN.search(q) or re.search(r"\b(?:year over year|how much .* change)\b", q)
    )
    ordinal = _ORDINAL.search(q)
    order = _ORDER.search(q)
    combine = _COMBINE.search(q)
    gap = _GAP.search(q)
    extreme = _EXTREME.search(q) and re.search(r"\b(?:among|between|which of|or)\b", q)
    if not (relative or change or ordinal or order or combine or gap or extreme):
        return None
    measures = measures_in(question)
    if len(measures) > 1 or (
        not measures
        and not (ordinal or _REFERENCE.search(q) or _BARE.fullmatch(q) or gap and has_comparison)
    ):
        return None
    subset = bool(_SUBSET.search(q))
    if ordinal and (subset or not measures or extreme):
        word = ordinal[1]
        position = _ORDINALS.index(word) + 1 if word in _ORDINALS else int(word[:-2])
        return ResultOperation(
            "rank", lower=bool(re.search(r"\b(?:lowest|fewest|least)\b", q)), ordinal=position
        )
    if order and subset:
        return ResultOperation(
            "rank", lower=bool(re.search(r"\b(?:lowest to|low to|ascending|fewest to)\b", q))
        )
    if extreme and not change:
        return ResultOperation(
            "rank", lower=bool(re.search(r"\b(?:lowest|fewest|least)\b", q)), ordinal=1
        )
    if (
        combine
        and subset
        and not re.search(r"\b(?:phases?|playoffs?|postseason|seasons|games|appearances)\b", q)
    ):
        return ResultOperation("combine")
    yes_no = bool(_QUESTION.search(q) and not re.search(r"\b(?:or|which|who)\b", q))
    if change and (
        relative or gap or re.search(r"\b(?:season|year|how much|how many|20\d\d)\b", q)
    ):
        return ResultOperation("change", lower=lower, yes_no=yes_no, decline=decline)
    if (
        gap
        or relative
        and (
            re.search(r"\b(?:than|compared|versus|vs|who|which|how (?:many|much))\b", q)
            or (measures or has_comparison)
            and " or " in q
        )
    ):
        return ResultOperation("gap", lower=lower, yes_no=yes_no)
    return None
