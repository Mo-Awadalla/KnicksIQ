"""Liveness and readiness probes with optional-dependency degradation."""

from __future__ import annotations

import asyncio
import secrets
from typing import Annotated

from basketball_core.archive_coverage import archive_coverage
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation.provider import provider_config
from app.conversation.store import StoreUnavailable, conversation_store
from app.core.config import get_settings
from app.core.db import get_db
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.services.qdrant_client import qdrant_health_status

router = APIRouter(tags=["health"])


@router.get("/health/live")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health")
async def health() -> dict[str, str]:
    return await live()


async def _store_status() -> str:
    # A random, nonexistent session exercises the same Redis script as chat recovery.
    try:
        async with asyncio.timeout(1):
            await conversation_store().current(secrets.token_urlsafe(32))
    except (StoreUnavailable, TimeoutError):
        return "unavailable"
    return "ok"


# Keep the version and coverage on one database snapshot, without fetching the manifest.
_ACTIVE_ARCHIVE = (
    select(
        DatasetRelease.version,
        DatasetRelease.season,
        func.max(Game.game_date).label("through"),
        func.aggregate_strings(Game.nba_game_id, ",").label("game_ids"),
        func.count()
        .filter(Game.data_status.in_(("events_ready", "analysis_ready")))
        .label("play_by_play_games"),
    )
    .outerjoin(
        Game,
        and_(
            Game.release_id == DatasetRelease.id,
            Game.season == DatasetRelease.season,
            Game.status == "final",
            or_(Game.home_team_id == "NYK", Game.away_team_id == "NYK"),
        ),
    )
    .where(DatasetRelease.status == "active", DatasetRelease.validation_passed.is_(True))
    .group_by(DatasetRelease.version, DatasetRelease.season)
)


@router.get("/health/ready")
async def ready(db: Annotated[AsyncSession, Depends(get_db)]):
    settings = get_settings()
    failures: list[str] = []
    archive = None
    try:
        release = (await db.execute(_ACTIVE_ARCHIVE)).one_or_none()
    except Exception:  # noqa: BLE001
        release = None
        failures.append("postgres")
    if release is not None:
        archive = archive_coverage(
            release.season,
            release.through.isoformat() if release.through else None,
            release.game_ids.split(",") if release.game_ids else (),
        )
        archive["play_by_play_games"] = release.play_by_play_games
    if settings.require_active_release and not settings.test_mode and release is None:
        failures.append("active_release")
    if settings.is_production:
        if settings.ip_hash_secret == "development-only-change-me":
            failures.append("ip_hash_secret")
        if settings.public_web_origin not in settings.cors_origins:
            failures.append("cors_origin")
        if settings.ai_provider == "openrouter" and not settings.openrouter_allowed_models:
            failures.append("openrouter_model_allowlist")

    optional = {
        "qdrant": await asyncio.to_thread(qdrant_health_status),
        "redis": "configured" if settings.redis_url else "disabled",
        "openrouter": (
            "disabled"
            if settings.ai_provider.lower() != "openrouter"
            else "configured"
            if settings.openrouter_api_key or settings.ai_api_key
            else "degraded"
        ),
    }
    body = {
        "status": "ready" if not failures else "not_ready",
        "data_version": release.version if release else None,
        "archive": archive,
        "required_failures": failures,
        "chat": {
            "store": await _store_status() if settings.redis_url else "disabled",
            "provider": "configured" if provider_config(settings) else "disabled",
        },
        "optional_dependencies": optional,
    }
    return JSONResponse(status_code=200 if not failures else 503, content=body)


@router.get("/health/rag")
async def rag_health() -> dict[str, object]:
    settings = get_settings()
    status = await asyncio.to_thread(qdrant_health_status)
    return {
        "status": status,
        "qdrant_enabled": settings.rag_qdrant_enabled,
        "qdrant_healthy": status == "ok",
    }
