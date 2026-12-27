"""Load a single release's game and player populations for a factual lookup."""

from __future__ import annotations

from app.models.box_score import PlayerGameStat
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.models.player import Player
from app.models.team import Team
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def load_archive(
    db: AsyncSession, release: DatasetRelease
) -> tuple[list[Game], list[tuple[PlayerGameStat, Player]], dict[str, str]]:
    """The release's Knicks games, their Knicks box-score rows, and team conferences."""
    games = list(
        (
            await db.execute(
                select(Game)
                .where(
                    Game.release_id == release.id,
                    Game.season == release.season,
                    (Game.home_team_id == "NYK") | (Game.away_team_id == "NYK"),
                )
                .order_by(Game.game_date, Game.id)
            )
        ).scalars()
    )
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
    return games, [(stat, player) for stat, player in rows], conferences
