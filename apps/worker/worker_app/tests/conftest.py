"""Isolate the database used by worker jobs and CLI tests."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import pytest

os.environ["TEST_MODE"] = "true"
os.environ["LOG_JSON"] = "false"


@pytest.fixture
async def worker_db() -> AsyncIterator[None]:
    from app.core.db import engine
    from app.models import Base

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
