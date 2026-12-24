"""Build the stat sheet from the newest season and the one before it."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.conversation.season_request import published
from app.conversation.stat_sheet import Sheet
from app.core.db import AsyncSessionLocal
from app.core.logging import get_logger
from app.models.box_score import PlayerGameStat
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.models.player import Player
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

ROTATION = 10
logger = get_logger("knicksiq.conversation")


def _one(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.1"), ROUND_HALF_UP)


async def _players(db: AsyncSession, release: DatasetRelease) -> list[Any]:
    p = PlayerGameStat
    minutes = func.sum(p.minutes)
    stmt = (
        select(
            Player.full_name,
            func.count(),
            minutes,
            func.sum(p.points),
            func.sum(p.field_goals_attempted),
            func.sum(p.free_throws_attempted),
            func.sum(p.three_pointers_made),
            func.sum(p.three_pointers_attempted),
            func.sum(p.rebounds),
            func.sum(p.assists),
            func.sum(p.plus_minus),
            func.count().filter(p.starter),
        )
        .join(Player, Player.id == p.player_id)
        .join(Game, Game.id == p.game_id)
        .where(
            p.release_id == release.id,
            p.team_id == "NYK",
            p.minutes > 0,
            Game.season_type == "regular",
            Game.status == "final",
        )
        .group_by(Player.full_name)
        .order_by(minutes.desc())
    )
    return list(await db.execute(stmt))


def _record(margins: Sequence[int]) -> str:
    return f"{sum(m > 0 for m in margins)}-{sum(m < 0 for m in margins)}"


async def _team(db: AsyncSession, release: DatasetRelease, opening: str) -> tuple[str, str]:
    """The Knicks' season in one line, and the league's shooting averages if we have them."""
    games = list(
        await db.scalars(
            select(Game)
            .where(
                Game.release_id == release.id,
                Game.status == "final",
                Game.season_type == "regular",
                Game.home_score.is_not(None),
            )
            .order_by(Game.game_date, Game.id)
        )
    )
    results = [
        (g.home_score - g.away_score, g.home_score, True)
        if g.home_team_id == "NYK"
        else (g.away_score - g.home_score, g.away_score, False)
        for g in games
        if "NYK" in (g.home_team_id, g.away_team_id)
    ]
    if not results:
        return "", ""
    margins = [margin for margin, _, _ in results]
    scored, count = sum(points for _, points, _ in results), len(results)
    line = (
        f"{opening} {_record(margins)}. "
        f"{_record([m for m in margins if abs(m) <= 5])} in games decided by five or fewer, "
        f"{_record([m for m in margins if abs(m) >= 10])} in games decided by ten or more, "
        f"{_record([m for m, _, home in results if home])} at home, "
        f"{_record([m for m, _, home in results if not home])} on the road, "
        f"{_record(margins[-10:])} in their last 10. They scored {_one(scored / count)} points "
        f"a game and allowed {_one((scored - sum(margins)) / count)}, a margin of "
        f"{_one(sum(margins) / count):+} a game."
    )
    if not await db.scalar(text("SELECT to_regclass('radar.game_stats')")):
        return line, ""
    season = {"season": release.season}
    faced = (await db.execute(text(_WINNING_TEAMS), season)).one()
    if faced[0] is not None and faced[0] + faced[1]:
        line += f" {faced[0]}-{faced[1]} against teams with winning records."
    league = (await db.execute(text(_LEAGUE), season)).one()
    if league[0] is None or league[1] is None:
        return line, ""
    return line, f"League average: {_one(league[1])}% from three, {_one(league[0])}% true shooting."


_LEAGUE = """SELECT 100.0*sum(points)/nullif(2*(sum(fga)+0.44*sum(fta)),0),
100.0*sum(fg3m)/nullif(sum(fg3a),0) FROM radar.game_stats
WHERE season=:season AND phase='regular' AND entity_type='team'"""
_WINNING_TEAMS = """WITH played AS (
  SELECT a.entity_id, a.opponent_team_id AS opponent, (a.points > b.points)::int AS won
  FROM radar.game_stats a JOIN radar.game_stats b
    ON b.game_id=a.game_id AND b.entity_type='team' AND b.entity_id=a.opponent_team_id
  WHERE a.season=:season AND a.phase='regular' AND a.entity_type='team'),
strong AS (SELECT entity_id FROM played GROUP BY entity_id HAVING avg(won) > 0.5)
SELECT sum(won), count(*)-sum(won) FROM played
WHERE entity_id='NYK' AND opponent IN (SELECT entity_id FROM strong)"""


def _line(row: Any) -> str:
    _, played, mins, pts, fga, fta, made, tried, reb, ast, pm, starts = row
    shot = ""
    if tried:
        shot = f"{_one(100 * made / tried)}% from three on {_one(tried / played)} threes a game, "
    if fga + fta:
        shot += f"{_one(100 * pts / (2 * (fga + 0.44 * fta)))}% true shooting, "
    role = "starter" if starts * 2 > played else "bench"
    if role == "bench" and starts:
        role = f"bench, with {starts} starts"
    elif role == "starter" and starts < played:
        role = f"starter, with {played - starts} off the bench"
    return (
        f"{shot}{_one(pts / played)} points, {_one(mins / played)} minutes, "
        f"{_one(reb / played)} rebounds, {_one(ast / played)} assists, plus-minus "
        f"{_one(pm / played):+} a game in {played} games, {role}"
    )


async def build_sheet(
    db: AsyncSession, release: DatasetRelease, previous: DatasetRelease | None
) -> Sheet | None:
    now, league = await _team(db, release, f"This season ({release.season}) the Knicks are")
    if not now:
        return None
    last = (await _team(db, previous, "Last season they finished"))[0] if previous else ""
    before = {row[0]: _line(row) for row in await _players(db, previous)} if previous else {}
    players = {row[0]: (_line(row), before.get(row[0], "")) for row in await _players(db, release)}
    return Sheet((now, last), league, players, tuple(players)[:ROTATION])


async def latest_sheet() -> Sheet | None:
    """The newest season beside the one before it, whichever season the fan mentions."""
    try:
        async with AsyncSessionLocal() as db:
            seasons = sorted(await published(db), key=lambda r: r.season, reverse=True)
            if not seasons:
                return None
            return await build_sheet(db, seasons[0], seasons[1] if len(seasons) > 1 else None)
    except SQLAlchemyError as exc:
        logger.warning("conversation.sheet_unavailable", error_type=type(exc).__name__)
        return None
