"""One regular-season population for answers, comparisons, roster and clutch game selection."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from functools import cached_property
from typing import NamedTuple

from app.models.box_score import PlayerGameStat
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.models.player import Player
from basketball_core import MODERN_REGULAR_GAMES
from basketball_core.analytics.calculations import true_shooting_attempts
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

RECENT = 10


def average(total: float, count: float) -> float:
    return float(
        (Decimal(str(total)) / Decimal(str(count))).quantize(Decimal("0.1"), ROUND_HALF_UP)
    )


class Record(NamedTuple):
    won: int
    lost: int

    def __str__(self) -> str:
        return f"{self.won}-{self.lost}"

    @property
    def games(self) -> int:
        return self.won + self.lost


class Final(NamedTuple):
    id: int
    day: date
    home: bool
    home_score: int
    away_score: int

    @property
    def margin(self) -> int:
        return (self.home_score - self.away_score) * (1 if self.home else -1)


def _record(games: Iterable[Final]) -> Record:
    won = lost = 0
    for game in games:
        won += game.margin > 0
        lost += game.margin < 0
    return Record(won, lost)


@dataclass(frozen=True)
class PlayerSeason:
    id: int
    full_name: str
    position: str | None
    games: int
    starts: int
    fga: int
    three_attempts: int
    total_plus_minus: int
    metrics: Mapping[str, float]

    @property
    def starter(self) -> bool:
        return self.starts * 2 > self.games


class LeagueRate(NamedTuple):
    numerator: int
    denominator: float

    @property
    def percent(self) -> float:
        return 100 * self.numerator / self.denominator

    @property
    def display(self) -> float:
        return average(100 * self.numerator, self.denominator)


@dataclass(frozen=True)
class SeasonFacts:
    release_id: int
    version: str
    season: str
    games: tuple[Final, ...]
    players: tuple[PlayerSeason, ...]
    league_rates: Mapping[str, LeagueRate]
    against_winners: Record | None
    roster_revision: datetime | None

    @cached_property
    def league(self) -> Mapping[str, float]:
        """Display values shared by season briefs and draft verification."""
        return {key: rate.display for key, rate in self.league_rates.items()}

    @property
    def complete(self) -> bool:
        return len(self.games) == MODERN_REGULAR_GAMES

    @cached_property
    def records(self) -> dict[str, Record]:
        games = self.games
        results = {
            "record": _record(games),
            "close_record": _record(g for g in games if abs(g.margin) <= 5),
            "blowout_record": _record(g for g in games if abs(g.margin) >= 10),
            "home_record": _record(g for g in games if g.home),
            "road_record": _record(g for g in games if not g.home),
            "last10_record": _record(games[-RECENT:]),
        }
        if self.against_winners:
            results["winning_teams_record"] = self.against_winners
        return results

    @cached_property
    def scoring(self) -> dict[str, float]:
        scored = sum(g.home_score if g.home else g.away_score for g in self.games)
        margin = sum(g.margin for g in self.games)
        games = len(self.games)
        return {
            "points": average(scored, games),
            "allowed": average(scored - margin, games),
            "margin": average(margin, games),
        }


async def _players(
    db: AsyncSession, release_id: int, games: tuple[Final, ...]
) -> tuple[PlayerSeason, ...]:
    p = PlayerGameStat
    minutes = func.sum(p.minutes)
    rows = await db.execute(
        select(
            Player.id,
            Player.full_name,
            Player.position,
            func.count(),
            func.count().filter(p.starter),
            minutes,
            func.sum(p.points),
            func.sum(p.field_goals_attempted),
            func.sum(p.free_throws_attempted),
            func.sum(p.three_pointers_made),
            func.sum(p.three_pointers_attempted),
            func.sum(p.rebounds),
            func.sum(p.assists),
            func.sum(p.turnovers),
            func.sum(p.plus_minus),
        )
        .join(Player, Player.id == p.player_id)
        .where(
            p.release_id == release_id,
            p.game_id.in_([g.id for g in games]),
            p.team_id == "NYK",
            p.minutes > 0,
        )
        .group_by(Player.id, Player.full_name, Player.position)
        .order_by(minutes.desc(), Player.id)
    )
    players = []
    for pid, name, pos, count, starts, mins, pts, fga, fta, made, tried, reb, ast, tov, pm in rows:
        metrics = {
            "points": average(pts, count),
            "points36": average(36 * pts, mins),
            "fga": average(fga, count),
            "minutes": average(mins, count),
            "rebounds": average(reb, count),
            "assists": average(ast, count),
            "turnovers": average(tov, count),
            "plus_minus": average(pm, count),
            "games": count,
        }
        if tried:
            metrics["three_pct"] = average(100 * made, tried)
            metrics["threes"] = average(tried, count)
        if opportunities := true_shooting_attempts(fga, fta):
            metrics["ts"] = average(100 * pts, opportunities)
        players.append(PlayerSeason(pid, name, pos, count, starts, fga, tried, pm, metrics))
    return tuple(players)


# League rows are published separately. Never mix them with another version of the archive.
_LEAGUE = """WITH teams AS (
    SELECT s.* FROM radar.game_stats s JOIN radar.embedding_models m USING (season)
    WHERE s.season=:season AND s.phase='regular' AND s.entity_type='team'
      AND m.side='player' AND m.archive_version=:version AND m.generation=:generation
), played AS (
    SELECT a.entity_id, a.opponent_team_id AS opponent, (a.points > b.points)::int AS won
    FROM teams a JOIN teams b ON b.game_id=a.game_id AND b.entity_id=a.opponent_team_id
), strong AS (SELECT entity_id FROM played GROUP BY entity_id HAVING avg(won) > 0.5)
SELECT sum(points),sum(fga),sum(fta),sum(fg3m),sum(fg3a),
       (SELECT sum(won) FROM played WHERE entity_id='NYK' AND opponent IN (SELECT * FROM strong)),
       (SELECT count(*) FROM played WHERE entity_id='NYK' AND opponent IN (SELECT * FROM strong))
FROM teams"""


async def _load(
    db: AsyncSession, release: DatasetRelease, generation: str | None, revision: datetime | None
) -> SeasonFacts:
    rows = await db.execute(
        select(
            Game.id, Game.game_date, Game.home_team_id == "NYK", Game.home_score, Game.away_score
        )
        .where(
            Game.release_id == release.id,
            Game.status == "final",
            Game.season_type == "regular",
            Game.home_score.is_not(None),
            Game.away_score.is_not(None),
            (Game.home_team_id == "NYK") | (Game.away_team_id == "NYK"),
        )
        .order_by(Game.game_date, Game.id)
    )
    games = tuple(Final._make(row) for row in rows)
    players = await _players(db, release.id, games) if games else ()
    league: dict[str, LeagueRate] = {}
    record = None
    if generation:
        totals = await db.execute(
            text(_LEAGUE),
            {
                "season": release.season,
                "version": release.version,
                "generation": generation,
            },
        )
        points, fga, fta, made, tried, won, count = totals.one()
        if count:
            record = Record(won, count - won)
        if tried:
            league["three_pct"] = LeagueRate(made, tried)
        if fga or fta:
            league["ts"] = LeagueRate(points, true_shooting_attempts(fga, fta))
    return SeasonFacts(
        release.id, release.version, release.season, games, players, league, record, revision
    )


# Game rows are immutable. Player metadata and the league projection can change independently.
_cache: dict[tuple[object, int, str, str | None, datetime | None], SeasonFacts] = {}
_loading = asyncio.Lock()


async def season_facts(db: AsyncSession, release: DatasetRelease) -> SeasonFacts:
    bind = db.get_bind()
    # This session is private to one read. Fetch both season keys in the same round trips.
    if "season_revisions" not in db.info:
        revision = select(func.max(Player.updated_at))
        projections = {}
        if bind.dialect.name == "postgresql":
            stamp, radar = (
                await db.execute(revision.add_columns(func.to_regclass("radar.embedding_models")))
            ).one()
            if radar:
                rows = await db.execute(
                    text(
                        "SELECT archive_version,generation FROM radar.embedding_models "
                        "WHERE side='player' AND archive_version IS NOT NULL"
                    )
                )
                projections = dict(rows.tuples().all())
        else:
            stamp = await db.scalar(revision)
        db.info["season_revisions"] = stamp, projections
    stamp, projections = db.info["season_revisions"]
    generation = projections.get(release.version)
    key = (bind.engine, release.id, release.version, generation, stamp)
    if key in _cache:
        return _cache[key]
    async with _loading:
        if key not in _cache:
            facts = await _load(db, release, generation, stamp)
            if len(_cache) >= 4:
                del _cache[next(iter(_cache))]
            _cache[key] = facts
        return _cache[key]
