"""Serialize activation and rollback of validated releases."""

from __future__ import annotations

import asyncpg
from app.models.dataset_release import DatasetRelease
from sqlalchemy import select, text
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
    # The restricted nightly writer owns status and activated_at, not the ORM audit column.
    audit = f", updated_at={now}" if isinstance(db, AsyncSession) else ""
    supersede = f"UPDATE {table} SET status='superseded'{audit} WHERE status='active'"
    promote = f"UPDATE {table} SET status='active', activated_at={now}{audit} WHERE id={param}"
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
