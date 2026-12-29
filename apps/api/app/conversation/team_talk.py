"""Opinions about this team: which messages are one, and what the model is asked to write."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from app.conversation.domain import Exchange
from app.conversation.gate import roster_question
from app.conversation.measure_request import measures_in
from app.conversation.persona import FAN_VOICE, facts_note
from app.conversation.stat_sheet import Sheet
from app.services.query_operations import normalize_text

PROMPT = (
    FAN_VOICE
    + """
Give your take and the tradeoff. Use the results below for observations, not their causes. \
An interpretation is your read, a recommendation is what you'd try, and a fan's assumption \
isn't a recorded event. If challenged, say what would distinguish the explanations. For example:
Not: "His minutes prove the coach trusts him." Instead: "He's still playing big minutes. \
I'd keep him out there for his passing."
Not: "They trap him every time." Instead: "If they bring two, I'd hit the roller early \
and make the weak side choose."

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


def challenged(message: str) -> bool:
    return bool(_CHALLENGE.fullmatch(normalize_text(message)))


def repeats(text: str, earlier: str, message: str) -> list[str]:
    """Reusing evidence is fine. Replaying the same answer isn't."""
    if (
        text.count("%") < 2
        or _ASKS_AGAIN.search(message)
        or normalize_text(text) != normalize_text(earlier)
    ):
        return []
    return ["You already gave that answer. Address the follow-up rather than repeating it."]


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


# A take and its fallback get the same scoped observation. Do not turn an
# unrelated scoring line into an answer when a draft fails review.
_LIMITS = {
    "rebounds": "Rebounds don't tell us who protected the rim or broke down on defense.",
    "assists": "Assists don't tell us how many good passes went unfinished.",
    "turnovers": "Those are all turnovers, not just bad passes.",
    "minutes": "Minutes show how much he played, not whether he was tired or hurt.",
    "plus_minus": "That's the team margin while he played, not his individual impact.",
    "points": "Scoring alone doesn't tell us how he got those shots.",
}


def player_basis(sheet: Sheet, subjects: Sequence[str], question: str) -> str:
    """Season averages only. A request for a filtered sample needs its own lookup."""
    if sheet.rules or len(subjects) != 1 or roster_question(question):
        return ""
    q = normalize_text(question)
    if re.search(
        r"\b(?:against|versus|vs|home|away|road|wins|losses|playoffs?|last \d+|"
        r"postseason|per \d+|total|starter|bench|in the fourth|last night|yesterday)\b",
        q,
    ):
        return ""
    keys = dict.fromkeys(m.key for m in measures_in(question))
    if re.search(r"\bpassing\b", q):
        keys.setdefault("assists")
    if not keys or not keys.keys() <= _LIMITS.keys():
        return ""
    name = subjects[0]
    now, last = sheet.players[name]
    if not now.player:
        return ""

    def values(metrics: Mapping[str, float]) -> str:
        return " and ".join(f"{metrics[k]} {k.replace('_', '-')}" for k in keys)

    line = f"{name} averages {values(now.values)} per game this season ({now.player.games} games)."
    if last.player:
        line += f" Last season it was {values(last.values)} per game."
    limit = "turnovers" if "turnovers" in keys else next(iter(keys))
    return f"{line} {_LIMITS[limit]}"


def conversation(
    sheet: Sheet,
    history: tuple[Exchange, ...],
    message: str,
    found: dict[str, Any] | None,
    subjects: tuple[str, ...],
    basis: str,
) -> list[dict[str, Any]]:
    if roster_question(message):
        roster = ", ".join(sheet.players)
        system = (
            f"{FAN_VOICE}\n{sheet.team[0].text}\nKnicks in this sample: {roster}.\n"
            "This is a hypothetical, not a report. Pick someone outside that list if asked "
            "for a target. Instead of 'They're shopping him because he can't defend', try "
            "'I'd make the offer for his passing. I'd use him to pick apart a trap.'"
        )
    else:
        system = (
            f"{PROMPT}{sheet.rules}\n\n{sheet.text}\n\n"
            "Answer like a short text. A useful distinction: 'His shot is down. I'd look "
            "at the quality of the looks first' rather than 'His shot is down because "
            "the looks are worse.' Use your own words."
        )
        if basis:
            system += f"\nRelevant evidence: {basis} Don't calculate from rounded averages."
        if len(subjects) == 1 and not sheet.rules:
            name = subjects[0]
            system += (
                "\nShot attempts aren't touches. We don't track touches or play calls. "
                "If the fan asks about a rate, give the relevant figures with their units "
                "and say whether they change your take."
            )
            for period, line in zip(("This", "Last"), sheet.players[name], strict=True):
                if line.player:
                    system += (
                        f"\n{period} season, {name}: {line.values['fga']} field goal attempts "
                        f"per game, {line.values['points36']} points per 36 minutes."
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
