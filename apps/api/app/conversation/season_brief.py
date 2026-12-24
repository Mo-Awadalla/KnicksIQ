"""Checked season evidence for judgments about the team: contenders, problems, weak links."""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

from app.conversation.domain import Exchange
from app.conversation.publication import PublishedClaim
from app.conversation.season_request import resolve_seasons
from app.models.box_score import PlayerGameStat
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.models.player import Player
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

if TYPE_CHECKING:
    from app.conversation.facts import FactDesk

ROTATION = 8
RECENT = 10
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


def _record(wins: int, losses: int) -> str:
    return f"{wins}-{losses}"


def _avg(total: float, count: float, signed: bool = False) -> str:
    value = (Decimal(str(total)) / Decimal(str(count))).quantize(Decimal("0.1"), ROUND_HALF_UP)
    return f"{value:+}" if signed else f"{value}"


async def season_brief(db: AsyncSession, release: DatasetRelease) -> list[PublishedClaim]:
    games = list(
        await db.scalars(
            select(Game)
            .where(
                Game.release_id == release.id,
                Game.status == "final",
                Game.season_type == "regular",
                Game.home_score.is_not(None),
                Game.away_score.is_not(None),
            )
            .order_by(Game.game_date, Game.id)
        )
    )
    games = [g for g in games if "NYK" in (g.home_team_id, g.away_team_id)]
    if not games:
        return []
    margins = [
        (g.home_score - g.away_score) * (1 if g.home_team_id == "NYK" else -1) for g in games
    ]
    scored = [g.home_score if g.home_team_id == "NYK" else g.away_score for g in games]
    ids = frozenset(g.id for g in games)
    key = f"{release.version}:brief"
    count = len(games)
    balance = sum((m > 0) - (m < 0) for m in margins)
    side = "above" if balance > 0 else "below" if balance < 0 else "at"

    def split(values: list[int]) -> str:
        return _record(sum(m > 0 for m in values), sum(m < 0 for m in values))

    claims = [
        PublishedClaim(
            f"{key}:record",
            f"Through {games[-1].game_date}, the Knicks are {split(margins)}, {side} .500, "
            f"in the {release.season} regular season.",
            game_ids=ids,
        ),
        PublishedClaim(
            f"{key}:scoring",
            f"They score {_avg(sum(scored), count)} points per game and allow "
            f"{_avg(sum(scored) - sum(margins), count)}, an average margin of "
            f"{_avg(sum(margins), count, signed=True)}.",
            game_ids=ids,
        ),
    ]
    close = [m for m in margins if abs(m) <= 5]
    wide = [m for m in margins if abs(m) >= 10]
    if close or wide:
        claims.append(
            PublishedClaim(
                f"{key}:margins",
                f"They are {split(close)} in games decided by five points or fewer and "
                f"{split(wide)} in games decided by ten or more.",
                game_ids=ids,
            )
        )
    if count > RECENT:
        recent = games[-RECENT:]
        claims.append(
            PublishedClaim(
                f"{key}:recent",
                f"They are {split(margins[-RECENT:])} in their last {RECENT} games.",
                game_ids=frozenset(g.id for g in recent),
            )
        )
    if await db.scalar(text("SELECT to_regclass('radar.game_stats')")):
        league = await db.scalar(
            text(
                "SELECT round(100.0 * sum(points)"
                " / nullif(2 * (sum(fga) + 0.44 * sum(fta)), 0), 1) FROM radar.game_stats"
                " WHERE season = :season AND phase = 'regular' AND entity_type = 'team'"
            ),
            {"season": release.season},
        )
        if league is not None:
            claims.append(
                PublishedClaim(
                    f"{key}:league",
                    f"League-wide true shooting is {league}% in the {release.season} "
                    "regular season.",
                )
            )
    minutes = func.sum(PlayerGameStat.minutes)
    rows = await db.execute(
        select(
            Player.full_name,
            func.count(),
            minutes,
            func.sum(PlayerGameStat.points),
            func.sum(PlayerGameStat.field_goals_attempted),
            func.sum(PlayerGameStat.free_throws_attempted),
            func.sum(PlayerGameStat.plus_minus),
        )
        .join(Player, Player.id == PlayerGameStat.player_id)
        .where(
            PlayerGameStat.release_id == release.id,
            PlayerGameStat.game_id.in_(ids),
            PlayerGameStat.team_id == "NYK",
            PlayerGameStat.minutes > 0,
        )
        .group_by(Player.id, Player.full_name)
        .order_by(minutes.desc(), Player.id)
        .limit(ROTATION)
    )
    for name, played, total, points, attempts, free_throws, plus_minus in rows:
        shots = 2 * (attempts + 0.44 * free_throws)
        shooting = f", {_avg(100 * points, shots)}% true shooting" if shots else ""
        claims.append(
            PublishedClaim(
                f"{key}:player:{name}",
                f"{name} averages {_avg(total, played)} minutes and {_avg(points, played)} "
                f"points per game{shooting} and a {plus_minus:+d} plus-minus "
                f"in {played} {'game' if played == 1 else 'games'}.",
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
