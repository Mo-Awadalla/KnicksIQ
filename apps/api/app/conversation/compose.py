"""Check a whole opinion or explanation before showing it to the fan."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx
from app.conversation import comparisons, team_talk
from app.conversation.provider import PRIVATE_ATTEMPTS, ProviderConfig, ProviderError
from app.services.query_operations import normalize_text

if TYPE_CHECKING:
    from app.conversation.turn import Turn

Pieces = list[tuple[str, bool]]


class Stop(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class Quality:
    calls: int = 0
    tool_rounds: int = 0
    prefetch: bool = False
    continuations: int = 0
    truncated: bool = False
    violations: list[str] = field(default_factory=list)


async def compose(
    turn: Turn, client: httpx.AsyncClient, config: ProviderConfig, messages: list[dict[str, Any]]
) -> str:
    """The best draft without its bad sentences, or the plain numbers. Empty if there are none."""
    limits, quality = turn.settings, turn.quality
    best, drafts = "", 0
    sheet = turn.publication.sheet
    published = turn.publication.shown
    history = turn.attempt.history
    earlier = (history[-1].reply.text or "") if history else ""
    previous = normalize_text(earlier) if team_talk.challenged(turn.attempt.message) else ""
    while drafts < PRIVATE_ATTEMPTS:
        offer = (
            sheet is not None
            and not drafts
            and quality.tool_rounds < limits.analyst_max_tool_rounds
        )
        try:
            completion, said, _ = await turn.call(client, config, messages, offer, private=True)
        except (Stop, ProviderError):
            if best or (previous and drafts):
                break
            raise
        if completion.tool_calls:
            if not offer:
                break
            await turn.use_tools(completion, said, messages)
            continue
        drafts += 1
        if team_talk.garbled(said):
            quality.violations.append("garbled")
            continue
        style = team_talk.repeats(said, earlier, turn.attempt.message) if earlier else []
        if comparisons.singles_out(said):
            style.append(comparisons.ALONE_NOTE)
        pieces = turn.publication.review(said, published)
        if completion.finish != "stop":
            style.append("It ran too long and got cut off. Keep it to four short sentences.")
            pieces = [*pieces[:-1], *((text, False) for text, _ in pieces[-1:])]
        unusable = [text for text, usable in pieces if not usable]
        pieces = [(text, ok and not comparisons.singles_out(text)) for text, ok in pieces]
        blocked = sum(not ok for _, ok in pieces)
        corrections: list[str] = []
        retry = drafts < PRIVATE_ATTEMPTS and quality.calls < limits.analyst_max_model_calls
        if retry and (style or blocked):
            # It's being rewritten anyway. As a fallback, keep only what needs no check.
            pieces = _plain(turn, pieces)
        else:
            try:
                pieces, corrections = await _compared(turn, client, config, pieces)
            except (Stop, ProviderError):
                pieces = _plain(turn, pieces)
            blocked = sum(not ok for _, ok in pieces)
        reply = team_talk.finished(pieces)
        if blocked and sheet and reply and (requested := sheet.named(turn.attempt.message)):
            # The remaining sentences may now be about a different player.
            survivors = sheet.named(reply)
            lost_subject = survivors and not set(requested).intersection(survivors)
            if lost_subject or (sheet.rules and not any(c.isdigit() for c in reply)):
                reply = sheet.fallback(requested) or reply
        # Check what would actually be sent, after invalid sentences have been removed.
        if previous and normalize_text(reply) == previous:
            reply = ""
            style.append(team_talk.RECHECK)
        if reply and not blocked and not style:
            return reply
        if reply:
            best = reply
        quality.violations += ["blocked_sentence"] * blocked + ["style"] * len(style)
        if not retry:
            break
        quality.continuations += 1
        # An unpublished answer isn't conversation history. Replaying it as an
        # assistant turn makes the writer apologize for things the fan never saw.
        messages.append(team_talk.rewrite_note(unusable, style, corrections))
    if not sheet:
        return best
    subjects = turn.publication.subjects
    passing = team_talk.passing_line(sheet, subjects, turn.attempt.message)
    if best and (not passing or "turnover" in best.lower()):
        return best
    fallback = passing or sheet.fallback(subjects)
    if previous and (not fallback or normalize_text(fallback) == previous):
        limit = sheet.qualification()
        if normalize_text(limit) == previous:
            return "Which part should I double-check?"
        return limit
    return fallback


def _to_check(turn: Turn, text: str) -> bool:
    """Whether the model's own words rank anyone. A looked-up fact is already checked."""
    for claim in turn.publication.facts.values():
        text = text.replace(claim.text.rstrip(".!?"), " ")
    return comparisons.needs_check(text)


def _plain(turn: Turn, pieces: Pieces) -> Pieces:
    return [(text, ok and not _to_check(turn, text)) for text, ok in pieces]


async def _compared(
    turn: Turn, client: httpx.AsyncClient, config: ProviderConfig, pieces: Pieces
) -> tuple[Pieces, list[str]]:
    """Check who the reply ranks above whom. With no call left, drop what can't be checked."""
    reply, sheet = team_talk.finished(pieces), turn.publication.sheet
    if not sheet or not any(ok and _to_check(turn, text) for text, ok in pieces):
        return pieces, []
    past = turn.attempt.history[-1] if turn.attempt.history else None
    earlier = (past.message, past.reply.text or "") if past else None
    request = comparisons.request(reply, turn.attempt.message, earlier)
    completion, raw, _ = await turn.call(client, config, request, False, private=True, exact=True)
    if completion.finish != "stop" or completion.tool_calls:
        raw = ""
    return comparisons.wrong_claims(sheet, comparisons.claims_in(raw), pieces)
