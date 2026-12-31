"""Load each published season once and share it between requests."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.models.box_score import PeriodScore, PlayerGameStat, TeamGameStat
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.models.game_event import GameEvent
from app.models.player import Player
from app.models.team import Team
from app.stats.archive import BOX, Archive, SeasonRows


async def published(db: AsyncSession) -> tuple[DatasetRelease, ...]:
    stmt = (
        select(DatasetRelease)
        .options(
            load_only(
                DatasetRelease.id,
                DatasetRelease.version,
                DatasetRelease.season,
                DatasetRelease.status,
                DatasetRelease.activated_at,
                DatasetRelease.validation_passed,
                DatasetRelease.source,
            )
        )
        .where(
            DatasetRelease.validation_passed.is_(True),
            or_(
                DatasetRelease.status == "active",
                and_(
                    DatasetRelease.status == "superseded", DatasetRelease.activated_at.is_not(None)
                ),
            ),
        )
        .order_by(
            (DatasetRelease.status == "active").desc(),
            DatasetRelease.activated_at.desc(),
            DatasetRelease.id.desc(),
        )
    )
    rows = (await db.scalars(stmt)).all()
    if not rows or rows[0].status != "active":
        return ()
    by_year = {}
    for release in rows:
        if release.season <= rows[0].season:
            by_year.setdefault(release.season, release)
    return tuple(by_year.values())


_RADAR = {"oreb": "oreb", "dreb": "dreb", "assists": "ast", "turnovers": "tov", "steals": "stl"}
_RADAR |= {"blocks": "blk", "fouls": "pf", "threes": "fg3m", "threes_att": "fg3a"}
_RADAR |= {key: key for key in ("points", "fgm", "fga", "ftm", "fta")}
_LEAGUE_BOX = ", ".join(
    f"{table}.{column} AS {prefix}{name}"
    for table, prefix in (("a", ""), ("b", "opp_"))
    for name, column in _RADAR.items()
)
_LEAGUE = f"""SELECT a.season, a.phase, a.game_date, a.entity_id AS team,
  a.opponent_team_id AS opponent,
  {_LEAGUE_BOX}
FROM radar.game_stats a
JOIN radar.game_stats b ON b.season=a.season AND b.game_id=a.game_id
  AND b.entity_type='team' AND b.entity_id=a.opponent_team_id
JOIN radar.embedding_models m ON m.season=a.season AND m.side='player'
  AND m.archive_version=:version
WHERE a.season=:season AND a.entity_type='team' ORDER BY a.game_date, a.game_id, a.entity_id"""


def _league(row: Any) -> dict[str, Any]:
    values = dict(row)
    day = values.pop("game_date").isoformat()
    for side in ("", "opp_"):
        values[f"{side}rebounds"] = values[f"{side}oreb"] + values[f"{side}dreb"]
    margin = values["points"] - values["opp_points"]
    return {**values, "date": day, "month": day[:7], "won": margin > 0, "margin": margin}


async def _load(db: AsyncSession, release: DatasetRelease, league: bool) -> SeasonRows:
    games = (
        await db.scalars(
            select(Game)
            .where(
                Game.release_id == release.id,
                Game.season == release.season,
                Game.status == "final",
                Game.home_score.is_not(None),
                Game.away_score.is_not(None),
                (Game.home_team_id == "NYK") | (Game.away_team_id == "NYK"),
            )
            .order_by(Game.game_date, Game.id)
        )
    ).all()
    ids = [game.id for game in games]

    async def rows(table: Any, columns: Sequence[str], *order: Any) -> Sequence[Any]:
        wanted = [getattr(table, name) for name in columns]
        found = await db.execute(select(*wanted).where(table.game_id.in_(ids)).order_by(*order))
        return found.all()

    box = ["game_id", "team_id", *BOX.values()]
    p = PlayerGameStat
    chronological = select(Game.game_date).where(Game.id == p.game_id).scalar_subquery()
    tables: dict[str, Sequence[Any]] = {
        "games": games,
        "team_boxes": await rows(TeamGameStat, box),
        "player_boxes": await rows(
            p, [*box, "player_id", "starter", "minutes", "plus_minus"], chronological, p.player_id
        ),
        "periods": await rows(PeriodScore, ["game_id", "team_id", "period", "points"]),
        "events": await rows(
            GameEvent,
            "game_id sequence period clock team_id player_id event_type description home_score "
            "away_score shot_type shot_distance_ft".split(),
            GameEvent.sequence,
        ),
        "players": (await db.execute(select(Player.id, Player.full_name))).all(),
        "league": [],
    }
    if league:
        found = await db.execute(
            text(_LEAGUE), {"season": release.season, "version": release.version}
        )
        tables["league"] = [_league(row) for row in found.mappings()]
    teams = {team.id: team for team in (await db.scalars(select(Team))).all()}
    return SeasonRows(release.season, tables, teams)


async def _leagues(db: AsyncSession) -> dict[str, str]:
    """Which league box scores stand behind each season. They can change under one release."""
    if db.get_bind().dialect.name != "postgresql" or not await db.scalar(
        select(func.to_regclass("radar.embedding_models"))
    ):
        return {}
    found = await db.execute(
        text("SELECT season, max(generation) FROM radar.embedding_models GROUP BY season")
    )
    return {season: generation for season, generation in found.all()}


_cache: dict[tuple[object, int, str, str], SeasonRows] = {}
_loading = asyncio.Lock()


async def archive(db: AsyncSession, releases: Sequence[DatasetRelease]) -> Archive:
    """The published seasons, newest first in `releases`. Replaced releases are dropped."""
    engine = db.get_bind()
    leagues = await _leagues(db)
    keys = {
        release.season: (engine, release.id, release.version, leagues.get(release.season, ""))
        for release in releases
    }
    if any(key not in _cache for key in keys.values()):
        async with _loading:
            for release in releases:
                key = keys[release.season]
                if key not in _cache:
                    _cache[key] = await _load(db, release, bool(key[-1]))
            for old in set(_cache) - set(keys.values()):
                del _cache[old]
    return Archive({season: _cache[key] for season, key in keys.items()}, releases[0].season)
