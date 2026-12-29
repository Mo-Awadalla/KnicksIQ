"""Load a single release's game and player populations for a factual lookup."""

from __future__ import annotations

from collections import defaultdict
from math import isclose

from app.models.box_score import PeriodScore, PlayerGameStat
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.models.player import Player
from app.models.team import Team
from basketball_core import RECONCILED_BOX_SOURCE
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession


async def load_archive(
    db: AsyncSession, release: DatasetRelease
) -> tuple[list[Game], list[tuple[PlayerGameStat, Player]], dict[str, str], set[int]]:
    """Load a release and establish which games account for all Knicks appearances."""
    query = (
        select(Game)
        .where(
            Game.release_id == release.id,
            Game.season == release.season,
            (Game.home_team_id == "NYK") | (Game.away_team_id == "NYK"),
        )
        .order_by(Game.game_date, Game.id)
    )
    complete: set[int] = set()
    periods: dict[int, tuple[int, int]] = {}
    if release.source == RECONCILED_BOX_SOURCE:
        games = list(await db.scalars(query))
        complete = {g.id for g in games if g.source_name == release.source}
    else:
        # Older bundles omit inactive players. A final score alone cannot tell us
        # how many minutes must be accounted for: each overtime adds 25.
        p = PeriodScore
        totals = (
            select(p.game_id, func.max(p.period).label("last"), func.sum(p.points).label("score"))
            .where(p.release_id == release.id, p.team_id == "NYK")
            .group_by(p.game_id)
            .having(func.min(p.period) == 1, func.count() == func.max(p.period))
            .subquery()
        )
        games = []
        for game, last, score in await db.execute(
            query.add_columns(totals.c.last, totals.c.score).outerjoin(
                totals, totals.c.game_id == Game.id
            )
        ):
            games.append(game)
            if last and last >= 4:
                periods[game.id] = last, score
    rows = list(
        (
            await db.execute(
                select(PlayerGameStat, Player)
                .join(Player)
                .join(Game, Game.id == PlayerGameStat.game_id)
                .where(
                    PlayerGameStat.release_id == release.id,
                    PlayerGameStat.game_id.in_([g.id for g in games]),
                    PlayerGameStat.team_id == "NYK",
                )
                # Appearance windows slice these rows after filtering out DNPs.
                .order_by(Game.game_date, Game.id, PlayerGameStat.player_id)
            )
        ).all()
    )
    conferences = {
        team_id: conference
        for team_id, conference in (
            await db.execute(select(Team.id, Team.conference).where(Team.conference.is_not(None)))
        ).all()
    }
    if periods:
        by_game: dict[int, list[PlayerGameStat]] = defaultdict(list)
        for stat, _ in rows:
            by_game[stat.game_id].append(stat)
        for game in games:
            if game.status != "final" or game.id not in periods:
                continue
            last, score = periods[game.id]
            stats = by_game[game.id]
            home = game.home_team_id == "NYK"
            opponent = game.away_score if home else game.home_score
            minutes = 48 + 5 * (last - 4)
            if (
                score == (game.home_score if home else game.away_score)
                and sum(s.points for s in stats) == score
                and sum(s.plus_minus for s in stats) == 5 * (score - opponent)
                and sum(s.starter for s in stats) == 5
                and all(0 <= s.minutes <= minutes for s in stats)
                and isclose(sum(s.minutes for s in stats), 5 * minutes, abs_tol=0.05)
            ):
                complete.add(game.id)
    return games, [(stat, player) for stat, player in rows], conferences, complete
