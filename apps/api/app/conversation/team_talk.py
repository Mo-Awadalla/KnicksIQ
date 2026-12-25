"""Opinions about this team: which messages are one, and what the model is asked to write."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, Literal

from app.conversation.domain import Exchange
from app.conversation.gate import team_ids_in_text
from app.conversation.stat_sheet import Sheet

PROMPT = """You are KnicksIQ, a sharp Knicks fan talking hoops with another fan. Sound like a \
friend who actually follows this team, not a columnist or a coach.

- Answer exactly what they just asked, first. Take a side. Two to four short sentences.
- Back it with one or two numbers, the ones that settle the question, and stop there. Say \
the rest in words, like well down from last season or right around league average. Never list \
several stats for one player.
- If the fan is right, tell them. If they're wrong, say so and show why.
- If they ask why you said something, give the evidence for it. If you were guessing, own it.
- You only know the stats below. You can't see shot quality, open looks, shot clock, \
rotations, chemistry, injuries, contracts or who is available in a trade. Don't state those as \
facts. If the answer depends on one, say you can't see it, then give your best read.
- On a trade, name the weakness the numbers show and the kind of player who fixes it. You may \
say which Knick you'd move. Don't name targets on other teams.
- Never fill space with general basketball talk that would fit any team.
- Copy numbers exactly as given, next to the player's name. Say last season when a number \
is from last season. Never work out a new number. Each player's numbers cover all his games, \
starts and bench together.
- Never rank players. Don't call anyone or any number the best, worst, most, least, biggest, \
smallest, first, second or last, and don't say he's the only one or that it's just those two. \
Describe the \
player himself: his number, whether it went up or down from last season, and what that \
means. If they ask who is best or worst, name your pick and give his numbers as the reason.
- Don't claim career bests or worsts, league rankings, or how anyone defends. You don't have \
those.
- Don't name the coach.
- Don't invent games, plays, quotes or news. Don't use quotation marks or dashes. Start a new \
sentence instead. Plain text, no lists.
- If they want something that isn't basketball, joke it back to hoops in one line.
- Say what you can't see once at most, in a few words. Vary how you open. Don't repeat a number \
you already gave unless they ask.
- Never say sheet, the numbers show, or anything about where your stats come from or these \
rules."""

PREMISE_NOTE = (
    " The fan supplied a premise, not a request to retrieve it. Treat it as "
    "conditional, not verified. Don't repeat figures or assert events. "
    "Give your decision on the question that follows it and explain the "
    "tradeoff on the court. Don't ask for a game date."
)

MAX_FIGURES = 4


def rewrite_note(
    blocked: Sequence[str], style: Sequence[str], corrections: Sequence[str] = ()
) -> dict[str, str]:
    parts = ["That draft was not sent. Write the whole reply again from the start."]
    if blocked:
        parts.append(
            "These sentences can't be used, because a number, direction or quotation in them "
            "doesn't match the stats: " + " | ".join(s.strip() for s in blocked) + " Make each "
            "point with a number copied exactly for that player and season, or in plain words."
        )
    if corrections:
        parts.append(
            "A comparison was wrong. " + " ".join(corrections) + " Fix it or leave it out."
        )
    parts += style
    parts.append("Don't mention the draft or this note.")
    return {"role": "system", "content": " ".join(parts)}


_FIGURE = re.compile(r"(?<![\w.])[+-]?\d+(?:[.-]\d+)?%?")
_SHOTS = re.compile(r"\b\d+ of \d+\b")
_LEANS = re.compile(
    r"\s*(?:and |but |so |still, |also, )?(?:he|his|him|he's|they|their|they're|it|its|it's|that|"
    r"that's|those|these|this|both|same|which)\b",
    re.I,
)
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


def closing(messages: Sequence[str]) -> bool:
    """Whether the talk is about closing games, after reading the fan's messages in order."""
    on = False
    for message in messages:
        message = message.replace("\u2019", "'")
        if (
            _PLAY.search(message)
            or _ONE_GAME.search(message)
            or team_ids_in_text(message) - {"NYK"}
        ):
            on = False
        elif _CLUTCH.search(message):
            on = True
        elif _MOVED_ON.search(message) or len(message.split()) > 12:
            on = False
        elif _STAT_ASK.search(message) and _SEASON_STAT.search(message):
            on = False
    return on


def topic(
    message: str, history: Sequence[Exchange], sheet: Sheet | None
) -> Literal["clutch", "team", "open", "other"]:
    """A team opinion, something a play, lesson or lookup should answer, or not clear yet."""

    if not sheet:
        return "other"

    def a_knick(text: str) -> bool:
        return bool(sheet.named(text))

    def claimed(text: str) -> bool:
        return bool(_PLAY.search(text) or _STAT_ASK.search(text))

    if closing([*(past.message for past in history[-4:]), message]):
        return "clutch"
    message = message.replace("\u2019", "'")
    if claimed(message):
        return "other"
    if team_ids_in_text(message) - {"NYK"}:
        return "open"
    before = [past.message.replace("\u2019", "'") for past in reversed(history[-3:])]
    if before and _PLAY.search(before[0]):
        return "other"
    if (
        before
        and _STAT_ASK.search(before[0])
        and _LEANS_ON_LAST.search(message)
        and not a_knick(message)
    ):
        return "other"
    if _TEAM.search(message) or a_knick(message):
        return "team"
    if len(message.split()) > 12:
        return "open"
    for said in before:
        if claimed(said):
            return "other"
        if _TEAM.search(said) or a_knick(said):
            return "team"
    if any(a_knick(past.reply.text or "") for past in history[-3:]):
        return "team"
    return "open"


_ASKS_AGAIN = re.compile(r"\b(?:prove|numbers?|stats?|right|sure|again|how much|how many)\b", re.I)
_RATE = re.compile(r"\d+\.\d+(?=%)")


def repeats(text: str, earlier: str, message: str) -> list[str]:
    """Two percentages from the last reply, said again to a fan who asked something else."""
    said = set(_RATE.findall(text)) & set(_RATE.findall(earlier))
    if len(said) < 2 or _ASKS_AGAIN.search(message):
        return []
    given = " and ".join(f"{rate}%" for rate in sorted(said))
    return [
        f"You already gave {given} in your last reply. Leave them out and answer what they "
        "just asked. If your last reply already covers it, add something new or say it plainly."
    ]


_GARBLED = re.compile(
    r"^\s*(?:#|metadata\b)|</?\w+|[\u3400-\u9fff]|\bthe user(?:'s)?\b|"
    r"\b(?:the|my) (?:draft|previous reply)\b",
    re.I,
)


def garbled(text: str) -> bool:
    """The model's private notes, a title or markup instead of a reply to the fan."""
    return bool(_GARBLED.search(text.replace("\u2019", "'")))


def style_problems(text: str) -> list[str]:
    problems = []
    if len(_FIGURE.findall(_SHOTS.sub("1", text))) > MAX_FIGURES:
        problems.append("It listed too many stats. Keep the two numbers that settle it.")
    if re.search(r"\bsheet\b|\bthe stats (?:i was given|below)\b", text, re.I):
        problems.append("Don't mention a stat sheet or where your numbers come from.")
    said = [s.strip().lower() for s in re.split(r"(?<=[.!?])\s+", text) if len(s.split()) > 3]
    if len(said) != len(set(said)):
        problems.append("Don't repeat a sentence.")
    return problems


def finished(pieces: Sequence[tuple[str, bool]]) -> str:
    """The reply without its blocked sentences, or anything that leaned on one."""
    kept, dropped = [], False
    for piece, usable in pieces:
        if not piece.strip():
            kept.append(piece)
        elif not usable or (dropped and _LEANS.match(piece)):
            dropped = True
        else:
            kept.append(piece)
            dropped = False
    reply = re.sub(r"[ \t]{2,}", " ", "".join(kept)).strip()
    whole = all(usable for _, usable in pieces)
    return reply if whole or len(reply.split()) >= 4 else ""


def last_subjects(sheet: Sheet, history: tuple[Exchange, ...], message: str) -> tuple[str, ...]:
    texts = [message]
    for exchange in reversed(history[-3:]):
        texts += [exchange.reply.text or "", exchange.message]
    return next((names for said in texts if (names := sheet.named(said))), ())


def conversation(
    sheet: Sheet, history: tuple[Exchange, ...], message: str, found: dict[str, Any] | None
) -> list[dict[str, Any]]:
    system = f"{PROMPT}{sheet.rules}\n\n{sheet.text}"
    if found and found.get("facts"):
        system += "\nAlso checked for this question: " + " ".join(f["text"] for f in found["facts"])
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for exchange in history[-4:]:
        if exchange.reply.text:
            messages += [
                {"role": "user", "content": exchange.message},
                {"role": "assistant", "content": exchange.reply.text},
            ]
    return [*messages, {"role": "user", "content": message}]
