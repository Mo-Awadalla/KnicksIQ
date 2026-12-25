"""What the talk is about, worked out from the fan's messages in one place.

Each message either names a topic, or leaves it where it was. It doesn't matter whether the last
reply finished: the fan still asked. Only code that quotes a reply needs that reply to be complete.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Literal

from app.conversation.domain import Exchange
from app.conversation.gate import team_ids_in_text
from app.conversation.stat_sheet import Sheet

Topic = Literal["clutch", "team", "play", "stat", "open"]
LONG = 12

_PLAY = re.compile(
    r"\b(?:"
    r"pick[- ]and[- ](?:roll|pop)|screen\w*|switch\w*|zone|coverage|hedge|blitz|closeouts?|"
    r"draw(?:ing)? up|set play|a play|their play|inbound\w*|timeout|help side|weak side|"
    r"double team|matchup|game plan|possession|crash\w*|paint|elbow|corner|cutters?|"
    r"space the floor|fast break|foul(?:s|ed)? if|in the bonus|second[- ]chance|"
    r"(?<!best )defenders?|open it up|change our (?:offense|defense)|"
    r"guard(?:ing)? (?:the|their|him|them|a|your)|help(?:s|ing)? on|helping inside|"
    r"stays? (?:attached|home)|close with|(?:has|off|handles?) the ball|ball handler|"
    r"need a (?:stop|bucket)|finish together|at center|an assist if|good shot (?:off|after)|"
    r"their (?:hot )?(?:big|wing|guard|lead guard|point guard)|would you use|quiz|"
    r"what (?:is|are|does) an?|"
    r"(?:how|who) (?:do|does|should|would|can|could) (?:we|you|i|they|he|the knicks) "
    r"(?:guard|defend|attack|stop|beat|run|use|cover))\b",
    re.I,
)
_STAT_ASK = re.compile(
    r"\b(?:"
    r"how many|averag\w*|per[- ]game|ppg|box score|(?:final )?score of|final score|total|"
    r"stats (?:for|from)|interesting stat|percentages?|regular[- ]season|shot mix|slices|"
    r"what(?:'s| is| was) .{0,20}record|record (?:against|at|on|in|vs)|appearances|drought|"
    r"(?:first|second|third|fourth) quarter|points allowed|led|leader|leads (?:the|us|our|in)|"
    r"as of|through|thru|last night|yesterday|tomorrow|(?:last|next|that) game|play next|"
    r"closest (?:\w+ ){0,3}game|(?:highest|lowest)[- ]scoring|from the line|numbers behind|"
    r"biggest (?:loss|win|run|lead|comeback)|in games|playoff games|different player|lately|"
    r"since the (?:championship|title)|(?:scoring|averaging) (?:more|less|better|worse)|"
    r"what season|latest|results|compared with|compare this season|recent form|scored \d+|"
    r"compare .{0,60}\b(?:points|assists|rebounds|threes|scorers|wins|losses)|"
    r"when (?:do|did|is|was) (?:the|we|they|he)|who won|"
    r"did \w+(?: \w+)? (?:score|play|win|have|do|beat|lose|shoot|make|grab))\b|\b20\d\d\b",
    re.I,
)
_TEAM = re.compile(
    r"\b(?:we|we're|our|us|knicks|team|roster|bench|starters?|starting (?:five|lineup)|rotation|"
    r"offense|defense|season|this year|the year|last year|minutes|garden|front office|"
    r"crunch time|close games|last shot)\b",
    re.I,
)


_LEANS_ON_LAST = re.compile(
    r"\b(?:he|his|him|he's|that|those)\b|^(?:compare|what about|how about|and|now)\b", re.I
)


_CLUTCH = re.compile(
    r"\b(?:clutch|crunch time|closers?|chok(?:e|es|ed|ing|ers?)|collaps(?:e|es|ed|ing)|"
    r"clos(?:e|ing) (?:(?:out|these|those|the|our|any) )*games?|close ones|"
    r"clos(?:e|ing) (?:\w+ )?(?:it |them )?out|finish(?:ing)? (?:out )?(?:games|them off)|"
    r"tight (?:games?|ones)|nail ?-?biters?|(?:one|two)[- ]possession games?|"
    r"(?:last|final|winning|big) shots?|game[- ]winners?|final (?:minutes?|seconds)|"
    r"down the stretch|(?:last|final) (?:few|two|three|five|\d) minutes|"
    r"(?:it's|games? (?:is|are|gets?)|when) close|fold(?:s|ed|ing)?|under pressure|"
    r"closing(?! (?:out )?(?:on|in|the gap))|finish(?:ing)? (?:\w+ )?off|"
    r"(?<!too )(?<!of )late(?! (?:season|last|this|november|december|january|round|bloomer))|"
    r"end of (?:the |close )?games?|game on the line|overtime|"
    r"(?:blow|blows|blew|blown|blowing|hold|holding|protect|protecting|lose|losing|give up|"
    r"giving up) (?:\w+ ){0,2}leads?|"
    r"(?:fall|falls|falling|fell) apart|in the (?:fourth|4th)|(?:fourth|4th) quarters?)\b",
    re.I,
)
_ONE_GAME = re.compile(
    r"\b(?:last night|yesterday|tonight|tomorrow|(?:last|next|that|this) game|closest game|\d{4}|"
    r"(?:jan|feb|mar|apr|oct|nov|dec)\w* \d+|"
    r"foul (?:or|up)|up (?:three|two|3|2)|worst|play-by-play|knicks'|score of|season series|"
    r"playoffs?|finals)\b",
    re.I,
)
_MOVED_ON = re.compile(
    r"\b(?:trad(?:e|es|ed|ing)|contend\w*|title|championship|bench|minutes|starters?|"
    r"starting|rotation|rebound\w*|overall|draft|sign|roster)\b",
    re.I,
)


_SEASON_STAT = re.compile(
    r"\b(?:points|assists|steals|blocks|averag\w*|per[- ]game|ppg|season|total|record|quarter)\b",
    re.I,
)
# Enough on its own to leave a play or a stat behind.
_VERDICT = re.compile(
    r"\b(?:contend\w*|washed|overrated|underrated|trad(?:e|es|ed|ing)|playoff team|any good|"
    r"better than|worse than|worth|best player|worst player|legit|cooked|for real|"
    r"(?:this|last) (?:year|season)|faith|hope|title|(?:fell|fallen|falling) off|struggl\w*|"
    r"slump\w*|declin\w*)\b",
    re.I,
)
_SAME_FOR = re.compile(r"^(?:what about|how about|and)\b", re.I)


def _next(now: Topic, message: str, names_knick: Callable[[str], bool]) -> Topic:
    """The topic after one more message from the fan."""
    message = message.replace("\u2019", "'")
    long, knick = len(message.split()) > LONG, names_knick(message)
    stat = bool(_STAT_ASK.search(message))
    one_game = bool(_ONE_GAME.search(message) or team_ids_in_text(message) - {"NYK"})
    if _PLAY.search(message):
        return "play"
    if not one_game and _CLUTCH.search(message):
        return "clutch"
    if now == "clutch" and not (
        one_game or long or _MOVED_ON.search(message) or (stat and _SEASON_STAT.search(message))
    ):
        return "clutch"
    if stat:
        return "stat"
    if team_ids_in_text(message) - {"NYK"}:
        return "open"
    if now == "stat" and _SAME_FOR.search(message) and len(message.split()) <= 4:
        return now
    if now in ("play", "stat") and not _VERDICT.search(message):
        if now == "play" or (_LEANS_ON_LAST.search(message) and not knick):
            return now
    if _TEAM.search(message) or knick or _VERDICT.search(message):
        return "team"
    if long:
        return "open"
    return "team" if now == "clutch" else now


def topic(
    message: str, history: Sequence[Exchange], sheet: Sheet | None
) -> Literal["clutch", "team", "open", "other"]:
    """Which path answers this. A play, lesson or lookup is "other"."""
    if not sheet:
        return "other"

    def names_knick(text: str) -> bool:
        return bool(sheet.named(text))

    now: Topic = "open"
    for past in history:
        now = _next(now, past.message, names_knick)
    now = _next(now, message, names_knick)
    if now in ("play", "stat"):
        return "other"
    if now == "open" and len(message.split()) <= LONG and not team_ids_in_text(message) - {"NYK"}:
        # A short message that names nothing is about whoever the last replies were about.
        if any(names_knick(past.reply.text or "") for past in history[-3:]):
            return "team"
    return now
