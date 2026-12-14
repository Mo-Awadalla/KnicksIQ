from __future__ import annotations

import re
from typing import Literal

_MATCHUP_MOVE = re.compile(
    r"\b(?:move|swap|switch|put|shift|slide)(?:s|ping|ing)? .{1,35} "
    r"(?:onto|on to|over to) .{0,34}?\b(guard|wing|ball handler|center)\b"
)
_PRIMARY_PICK = re.compile(r"\bwho (?:are you|would you) (?:put(?:ting)?|start(?:ing)?) on\b")
_SWITCH_ADVICE = re.compile(
    r"\b(?:should (?:we|they|the knicks)|would you|why not|do we|can we|"
    r"is it worth|if we)\b.{0,45}\bswitch(?:es|ing)?\b"
)
_PRIOR_ACTION = re.compile(r"\b(?:off (?:that|it)|after (?:that|doing that)|from that|still get)\b")


def court_intent(
    q: str,
) -> Literal["teach", "beat", "choice", "assignment", "matchup", "timing", "read"]:
    if _MATCHUP_MOVE.search(q) or primary_matchup_pick(q):
        return "matchup"
    if re.search(r"\bhow long\b.*\b(?:wait|before|give)\b.*\b(?:change|adjust|switch)\w*\b", q):
        return "timing"
    if re.search(r"\b(?:different|same) (?:rule|role|job)\b", q):
        return "assignment"
    if re.search(
        r"\b(?:why not|what (?:is|s) the alternative|"
        r"(?:what|which) (?:defensive )?(?:coverage|scheme) would)\b",
        q,
    ):
        return "choice"
    if re.search(r"\b(?:how|when)\b.*\b(?:defender|man|guard)\b.*\b(?:beat|beaten)\b", q):
        return "beat"
    if re.search(
        r"\b(?:what (?:does|do) .+ mean|what (?:is|s) (?:a|an|the) "
        r"(?:pick|screen|roll|pop|switch|drop|blitz|zone|help|rebound)\w*)\b",
        q,
    ):
        return "teach"
    return "read"


def requests_counter(q: str) -> bool:
    return bool(
        re.search(
            r"\b(?:adjust(?:ment)?|counter(?:move)?|change (?:it|things|the play)|"
            r"open (?:it|things|the floor) up|different (?:play|action)|"
            r"what (?:else|would you do instead)|another (?:play|option))\b",
            q,
        )
        and court_intent(q) != "timing"
    )


def primary_matchup_pick(q: str) -> bool:
    return bool(_PRIMARY_PICK.search(q))


def wing_to_guard(q: str) -> bool:
    move = _MATCHUP_MOVE.search(q)
    return bool(move and move[1] in {"guard", "ball handler"} and re.search(r"\bwing\b", q))


def switch_advice(q: str) -> bool:
    return bool(_SWITCH_ADVICE.search(q))


def refers_to_action(q: str) -> bool:
    return bool(_PRIOR_ACTION.search(q))


def tactical_followup(q: str) -> bool:
    return bool(
        refers_to_action(q)
        and re.search(r"\b(?:can|could|would|what if)\b", q)
        and re.search(r"\b(?:shot|pass|catch|layup|drive|open)\b", q)
    )
