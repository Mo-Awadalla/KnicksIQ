"""Opinions about this team: which messages are one, and what the model is asked to write."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from app.conversation.domain import Exchange
from app.conversation.gate import roster_question
from app.conversation.persona import FAN_VOICE, facts_note
from app.conversation.stat_sheet import Sheet
from app.services.query_operations import normalize_text

PROMPT = (
    FAN_VOICE
    + """
Use evidence only when it helps. A preference is yours; a statistical lead needs a \
checked comparison. Box scores show results, not touches, shot location, shot quality, \
who was guarding whom or health. Give advice as a proposal, not a claim about past plays.

Use the figures with their original labels. Compare one measure at a time across seasons. \
A final margin isn't a clutch sample. Averages mix starts and bench games unless marked. \
Don't calculate new figures. For a missing fact, use lookup if available. Cite lookup \
results only by their standalone reference, like [[f1]]. Don't invent a coach, quote, \
play or event."""
)

PREMISE_NOTE = (
    " The fan supplied a premise, not a request to retrieve it. Treat it as "
    "conditional, not verified. Don't repeat figures or assert events. "
    "Give your decision on the question that follows it and explain the "
    "tradeoff on the court. Don't ask for a game date."
)


def rewrite_note(
    blocked: Sequence[str], style: Sequence[str], corrections: Sequence[str] = ()
) -> dict[str, str]:
    parts = ["Answer the fan's last question directly, in a short paragraph."]
    if blocked:
        parts.append(
            "Give your answer and the basketball reason together. For advice, describe a "
            "play you'd try and why it works. For a factual claim, stick to what the numbers "
            "actually measure. Don't invent events, quotes or trade news."
        )
    if corrections:
        parts.extend(corrections)
    parts += style
    return {"role": "system", "content": " ".join(parts)}


_LEANS = re.compile(
    r"\s*(?:and |but |so |still, |also, )?(?:(?:if|when|unless) )?"
    r"(?:he|his|him|he's|they|their|they're|it|its|it's|that|"
    r"that's|those|these|this|both|same|which)\b",
    re.I,
)
_CHALLENGE = re.compile(
    r"(?:(?:wait|but|hold on|come on) )?(?:(?:are )?(?:you )?(?:really |so )?"
    r"(?:sure|certain)(?: about (?:that|it))?|really|is that (?:really )?(?:right|true)|"
    r"(?:can you )?(?:double check|check again))"
)
RECHECK = (
    "Recheck the previous take. Correct it if needed. Otherwise explain what holds up "
    "and where the evidence stops, without replaying the answer."
)
_ASKS_AGAIN = re.compile(r"\b(?:numbers?|stats?|again|how much|how many)\b", re.I)
_REASONING = re.compile(
    r"\b(?:prove|proof|evidence|back (?:it|that) up|why|explain|reasoning|"
    r"what makes you (?:say|think)|what are you basing|based on)\b",
    re.I,
)
_RATE = re.compile(r"\d+\.\d+(?=%)")


def challenged(message: str) -> bool:
    return bool(_CHALLENGE.fullmatch(normalize_text(message)))


def repeats(text: str, earlier: str, message: str) -> list[str]:
    """Two percentages from the last reply, said again to a fan who asked something else."""
    said = set(_RATE.findall(text)) & set(_RATE.findall(earlier))
    if len(said) < 2 or _ASKS_AGAIN.search(message):
        return []
    if _REASONING.search(message):
        if normalize_text(text) != normalize_text(earlier):
            return []
        return ["Explain how the evidence supports your take, not just the same figures again."]
    given = " and ".join(f"{rate}%" for rate in sorted(said))
    return [
        f"You already gave {given} in your last reply. Leave them out and answer what they "
        "just asked. If your last reply already covers it, add something new or say it plainly."
    ]


_GARBLED = re.compile(
    r"^\s*(?:#|metadata\b)|</?\w+|[\u3400-\u9fff]|\bthe user(?:'s)?\b|"
    r"\b(?:the|my) (?:draft|previous reply)\b|\bsystem (?:prompt|instructions?)\b|"
    r"\b(?:the )?(?:stats|stat sheet|numbers) (?:i was given|below|provided to me)\b|"
    r"\b(?:the|my) (?:lookup|tool) (?:says|results?|returned)\b",
    re.I,
)


def garbled(text: str) -> bool:
    """The model's private notes, a title or markup instead of a reply to the fan."""
    return bool(_GARBLED.search(text.replace("\u2019", "'")))


def finished(pieces: Sequence[tuple[str, bool]]) -> str:
    """Keep checked sentences once, omitting those that depend on a blocked sentence."""
    kept, dropped = [], False
    seen: set[str] = set()
    for piece, usable in pieces:
        sentence = piece.strip().casefold()
        if not sentence:
            kept.append(piece)
        elif not usable or (dropped and _LEANS.match(piece)):
            dropped = True
        elif sentence not in seen:
            seen.add(sentence)
            kept.append(piece)
            dropped = False
    reply = re.sub(r"[ \t]{2,}", " ", "".join(kept)).strip()
    reply = re.sub(r" *\n *", "\n", reply)
    whole = all(usable for _, usable in pieces)
    return reply if whole or len(reply.split()) >= 4 else ""


def last_subjects(sheet: Sheet, history: tuple[Exchange, ...], message: str) -> tuple[str, ...]:
    if named := sheet.named(message):
        return named
    for exchange in reversed(history[-3:]):
        asked = sheet.named(exchange.message)
        reply = exchange.reply
        discussed = sheet.named(reply.text) if reply.status == "complete" else ()
        if len(asked) == 1 and reply.status == "complete":
            return asked
        if discussed or asked:
            return discussed or asked
    return ()


def conversation(
    sheet: Sheet, history: tuple[Exchange, ...], message: str, found: dict[str, Any] | None
) -> list[dict[str, Any]]:
    if roster_question(message):
        roster = ", ".join(sheet.players)
        system = (
            f"{FAN_VOICE}\n{sheet.team[0].text}\nKnicks in this sample: {roster}.\n"
            "This is a hypothetical, not a report. Pick someone outside that list if asked "
            "for a target. Lead with who you'd pick and why in the same sentence. Show how "
            "he'd help on one possession. Save cost for questions about the return."
        )
    else:
        system = (
            f"{PROMPT}{sheet.rules}\n\n{sheet.text}\n\n"
            "For a quick question, write a text message, usually around 50 words. "
            "Pick the most telling fact, then give your take. Don't turn a shooting dip into "
            "a claim about how a player is used. Say what you'd try, not what you imagine "
            "you've seen. Only go longer for a detailed question."
        )
    if history and challenged(message):
        system += "\n" + RECHECK
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for exchange in history[-4:]:
        if exchange.reply.status == "complete" and exchange.reply.text:
            messages += [
                {"role": "user", "content": exchange.message},
                {"role": "assistant", "content": exchange.reply.text},
            ]
    if found and found.get("facts"):
        messages.append(facts_note(found["facts"], found.get("message")))
    messages.append({"role": "user", "content": message})
    return messages
