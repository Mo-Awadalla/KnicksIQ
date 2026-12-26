"""Checked season evidence for judgments about the team: contenders, problems, weak links."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from app.conversation.domain import Exchange
from app.conversation.publication import PublishedClaim
from app.conversation.season_facts import RECENT, season_facts
from app.conversation.season_request import resolve_seasons
from app.models.dataset_release import DatasetRelease
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

if TYPE_CHECKING:
    from app.conversation.facts import FactDesk

ROTATION = 8
_JUDGMENT = re.compile(
    r"\b(?:contenders?|legit|for real|weak(?:est)? links?|"
    r"(?:went|gone|going|goes) wrong|what['’]?s wrong|"
    r"(?:biggest|main|real) (?:problem|issue|weakness)|"
    r"who['’]?s (?:struggling|underperforming|the problem|holding us back|hurting us)|"
    r"who (?:is|has been) (?:struggling|underperforming|the problem|holding us back|hurting us)|"
    r"how (?:good|bad) (?:are|is) (?:we|they|the knicks|this team)|"
    r"how (?:are|have) (?:we|they|the knicks) (?:been )?(?:doing|playing) "
    r"(?:this season|so far|this year))\b",
    re.I,
)
_RECENT = re.compile(r"\b(?:lately|recently|recent|last \d+|last (?:few|couple))\b", re.I)
_FOLLOWUP = re.compile(r"\b(?:who|which|what|name|that|why|he|him|them)\b", re.I)
_STAT_ASK = re.compile(
    r"\b(?:how many|points?|rebounds?|assists?|score|stats?|averag\w*|per game|percent\w*|"
    r"shoot\w*|minutes|record|last game|playoffs?|season)\b",
    re.I,
)


def judgment(message: str, history: tuple[Exchange, ...]) -> bool:
    if _RECENT.search(message):
        return False
    if _JUDGMENT.search(message):
        return True
    if not _short_followup(message):
        return False
    for exchange in reversed(history[-3:]):
        if _JUDGMENT.search(exchange.message):
            return True
        if not _short_followup(exchange.message):
            return False
    return False


def _short_followup(message: str) -> bool:
    return (
        len(message.split()) <= 8
        and bool(_FOLLOWUP.search(message))
        and not _STAT_ASK.search(message)
    )


async def season_brief(db: AsyncSession, release: DatasetRelease) -> list[PublishedClaim]:
    facts = await season_facts(db, release)
    if not facts.games:
        return []
    ids = frozenset(g.id for g in facts.games)
    key = f"{release.version}:brief"
    records, scoring = facts.records, facts.scoring
    record = records["record"]
    side = "above" if record.won > record.lost else "below" if record.won < record.lost else "at"
    claims = [
        PublishedClaim(
            f"{key}:record",
            f"Through {facts.games[-1].day}, the Knicks are {record}, {side} .500, "
            f"in the {release.season} regular season.",
            game_ids=ids,
            record_margin=record.won - record.lost,
        ),
        PublishedClaim(
            f"{key}:scoring",
            f"They score {scoring['points']} points per game and allow "
            f"{scoring['allowed']}, an average margin of {scoring['margin']:+}.",
            game_ids=ids,
        ),
    ]
    close, wide = records["close_record"], records["blowout_record"]
    if close.games or wide.games:
        claims.append(
            PublishedClaim(
                f"{key}:margins",
                f"They are {close} in games decided by five points or fewer and "
                f"{wide} in games decided by ten or more.",
                game_ids=ids,
            )
        )
    if len(facts.games) > RECENT:
        claims.append(
            PublishedClaim(
                f"{key}:recent",
                f"They are {records['last10_record']} in their last {RECENT} games.",
                game_ids=frozenset(g.id for g in facts.games[-RECENT:]),
            )
        )
    if "ts" in facts.league:
        claims.append(
            PublishedClaim(
                f"{key}:league",
                f"League-wide true shooting is {facts.league['ts']}% in the {release.season} "
                "regular season.",
            )
        )
    for player in facts.players[:ROTATION]:
        m = player.metrics
        shooting = f", {m['ts']}% true shooting" if "ts" in m else ""
        claims.append(
            PublishedClaim(
                f"{key}:player:{player.full_name}",
                f"{player.full_name} averages {m['minutes']} minutes and {m['points']} "
                f"points per game{shooting} and a {player.total_plus_minus:+d} plus-minus "
                f"in {player.games} {'game' if player.games == 1 else 'games'}.",
                game_ids=ids,
            )
        )
    return claims


async def brief_facts(desk: FactDesk, message: str) -> list[dict[str, str]]:
    try:
        db, releases = await desk._open()
        plan = resolve_seasons(releases, message, desk.state)
        if not plan.releases:
            return []
        desk.season = plan.releases[0].season
        claims = await season_brief(db, plan.releases[0])
    except SQLAlchemyError:
        return []
    finally:
        await desk.close()
        desk._releases = None
    return [{"ref": ref, "text": c.text} for c in claims if (ref := desk._register(c))]


JUDGMENT_NOTE = (
    "The fan wants your judgment of the team. Use two or three short sentences and at most "
    "two references. Base the judgment on these checked facts, not on reputation. If the "
    "record contradicts the hype, say so once, not in every reply. Answer the newest question "
    "directly. Write a reference alone as its own sentence, like "
    "[[f1]]. Never write a number yourself, including a record such as 13-12; cite the "
    "reference instead. You have not watched these games, so offer causes as likely "
    "explanations or things to watch, never as events you saw. To name a weak link, look for "
    "heavy minutes with a negative plus-minus or true shooting below the league figure, name "
    "one player and cite his line. If the fan is confused, restate your point more simply. "
    "Plus-minus and short samples are noisy, so call them a clue."
)
