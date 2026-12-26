"""Opinions about this team: which messages are one, and what the model is asked to write."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from app.conversation.domain import Exchange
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
_CHALLENGE = re.compile(
    r"(?:are )?(?:you )?(?:really |so )?sure(?: about (?:that|it))?|really|is that (?:right|true)"
)
RECHECK = (
    "The fan is challenging your last answer. Check it against the evidence again. "
    "Correct any mistake. Otherwise say what you're confident about and what the numbers "
    "can't prove. Don't repeat your answer."
)
_ASKS_AGAIN = re.compile(r"\b(?:prove|numbers?|stats?|again|how much|how many)\b", re.I)
_RATE = re.compile(r"\d+\.\d+(?=%)")


def challenged(message: str) -> bool:
    return bool(_CHALLENGE.fullmatch(message.lower().strip(" \n.!?")))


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
    if named := sheet.named(message):
        return named
    for exchange in reversed(history[-3:]):
        asked = sheet.named(exchange.message)
        reply = exchange.reply
        discussed = sheet.named(reply.text) if reply.status == "complete" else ()
        if len(asked) == 1 and asked[0] in discussed:
            return asked
        if discussed or asked:
            return discussed or asked
    return ()


def conversation(
    sheet: Sheet, history: tuple[Exchange, ...], message: str, found: dict[str, Any] | None
) -> list[dict[str, Any]]:
    system = f"{PROMPT}{sheet.rules}\n\n{sheet.text}"
    if history and challenged(message):
        system += "\n" + RECHECK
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
