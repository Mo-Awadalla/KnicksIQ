"""Active-release transitions and public read scoping."""

from __future__ import annotations

from typing import Any

import asyncpg
from app.core.config import get_settings
from app.models.box_score import PlayerGameStat
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.models.player import Player
from app.models.team import Team
from sqlalchemy import exists, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

_ACTIVATION_LOCK = "SELECT pg_advisory_xact_lock(hashtext('knicksiq:active-release'))"


async def activate_release(db: AsyncSession, release: DatasetRelease) -> None:
    """Activate a bundle or roll back to an earlier one inside the caller's transaction."""
    await lock_release_activation(db)
    await activate_locked_release(db, release.id)


async def lock_release_activation(db: AsyncSession | asyncpg.Connection) -> None:
    """Serialize publishers even on first activation. Always take this before the Radar lock."""
    if isinstance(db, AsyncSession):
        if db.get_bind().dialect.name == "postgresql":
            await db.execute(text(_ACTIVATION_LOCK))
        return
    if not db.is_in_transaction():
        raise ValueError("Release activation requires a caller transaction")
    await db.execute(_ACTIVATION_LOCK)


async def activate_locked_release(db: AsyncSession | asyncpg.Connection, release_id: int) -> bool:
    """Recheck validation and switch rows within the caller's serialized transaction."""
    sqlite = isinstance(db, AsyncSession) and db.get_bind().dialect.name == "sqlite"
    table = "dataset_releases" if sqlite else "public.dataset_releases"
    param = ":target" if isinstance(db, AsyncSession) else "$1"
    candidate = f"SELECT status FROM {table} WHERE id={param} AND validation_passed"
    if not sqlite:
        candidate += " FOR UPDATE"
    if isinstance(db, AsyncSession):
        status = await db.scalar(text(candidate), {"target": release_id})
    else:
        if not db.is_in_transaction():
            raise ValueError("Release activation requires a caller transaction")
        status = await db.fetchval(candidate, release_id)
    if status is None:
        raise ValueError("Only a validated release can be activated")
    if status == "active":
        return False

    now = "CURRENT_TIMESTAMP" if sqlite else "statement_timestamp()"
    supersede = f"UPDATE {table} SET status='superseded', updated_at={now} WHERE status='active'"
    promote = (
        f"UPDATE {table} SET status='active', activated_at={now}, updated_at={now} WHERE id={param}"
    )
    if isinstance(db, AsyncSession):
        # Populate both rows in the identity map, including a previously active release.
        for sql in (supersede, promote):
            changed = select(DatasetRelease).from_statement(text(sql + " RETURNING *"))
            await db.execute(
                changed.execution_options(populate_existing=True), {"target": release_id}
            )
    else:
        await db.execute(supersede)
        await db.execute(promote, release_id)
    return True


def enforces_active_release() -> bool:
    """Whether a reader must be limited to the validated active release.

    Production always enforces the boundary. Development enforces it whenever a
    developer has not explicitly opted out, so a development server cannot serve
    historical or staged rows that production would hide.
    """
    settings = get_settings()
    return settings.is_production or (not settings.test_mode and settings.require_active_release)


def _active_release_id() -> Any:
    """The validated active release id.

    The system invariant is exactly one active validated release. A scalar subquery
    keeps that invariant loud: two active rows raise instead of silently unioning two
    releases into one public read.
    """
    return (
        select(DatasetRelease.id)
        .where(
            DatasetRelease.status == "active",
            DatasetRelease.validation_passed.is_(True),
        )
        .scalar_subquery()
    )


def restrict_to_active_release(stmt: Any) -> Any:
    if not enforces_active_release():
        return stmt
    return stmt.where(Game.release_id == _active_release_id())


def restrict_players_to_active_release(stmt: Any) -> Any:
    """Keep only players who appear in the active release's box-score facts."""
    if not enforces_active_release():
        return stmt
    member = exists(
        select(PlayerGameStat.id).where(
            PlayerGameStat.player_id == Player.id,
            PlayerGameStat.release_id == _active_release_id(),
        )
    )
    return stmt.where(member)


def restrict_teams_to_active_release(stmt: Any) -> Any:
    """Keep only teams that appear in an active-release game.

    Games are the authoritative membership source: a summary-only game still names
    both teams, while box-score facts may be absent for it.
    """
    if not enforces_active_release():
        return stmt
    active = _active_release_id()
    home = select(Game.home_team_id).where(Game.release_id == active)
    away = select(Game.away_team_id).where(Game.release_id == active)
    return stmt.where(or_(Team.id.in_(home), Team.id.in_(away)))
