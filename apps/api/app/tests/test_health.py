"""Operational health response tests."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

from app.api import health
from app.services import qdrant_client


async def test_ready_distinguishes_disabled_optional_services(client, monkeypatch):
    settings = SimpleNamespace(
        require_active_release=False,
        test_mode=True,
        is_production=False,
        rag_qdrant_enabled=False,
        redis_url=None,
        ai_provider="mock",
        openrouter_api_key=None,
        ai_api_key=None,
    )
    monkeypatch.setattr(health, "get_settings", lambda: settings)
    monkeypatch.setattr(qdrant_client, "get_settings", lambda: settings)

    response = await client.get("/health/ready")

    assert response.status_code == 200
    assert response.json()["archive"] is None
    assert response.json()["optional_dependencies"] == {
        "qdrant": "disabled",
        "redis": "disabled",
        "openrouter": "disabled",
    }


async def test_ready_distinguishes_pending_qdrant_checks_from_failures(client, monkeypatch):
    settings = health.get_settings().model_copy(update={"rag_qdrant_enabled": True})
    monkeypatch.setattr(health, "get_settings", lambda: settings)
    monkeypatch.setattr(qdrant_client, "get_settings", lambda: settings)
    monkeypatch.setattr(qdrant_client, "_health_future", None)
    monkeypatch.setattr(qdrant_client, "_health_checked_at", 0.0)
    monkeypatch.setattr(qdrant_client, "_health_result", "checking")
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(qdrant_client, "time", SimpleNamespace(monotonic=lambda: clock.now))

    release_initial = Event()
    release_refresh = Event()
    checks = iter(((release_initial, True), (release_refresh, False)))

    def inspect(_client=None):
        release, usable = next(checks)
        if not release.wait(timeout=5) or not usable:
            raise TimeoutError("Qdrant request deadline elapsed")
        return {"usable": True}

    async def qdrant_status():
        response = await client.get("/health/ready")
        assert response.status_code == 200
        return response.json()["optional_dependencies"]["qdrant"]

    monkeypatch.setattr(qdrant_client, "inspect_retrieval_targets", inspect)
    with ThreadPoolExecutor(max_workers=1) as pool:
        monkeypatch.setattr(qdrant_client, "_health_pool", pool)
        try:
            pending = await qdrant_status()
            release_initial.set()
            healthy = await qdrant_status()
            clock.now += 31
            refreshing = await qdrant_status()
            release_refresh.set()
            failed = await qdrant_status()
        finally:
            release_initial.set()
            release_refresh.set()

    assert [pending, healthy, refreshing, failed] == ["checking", "ok", "ok", "degraded"]


async def test_missing_release_schema_returns_not_ready(client):
    from app.core.db import get_db

    class MissingSchema:
        async def execute(self, statement):
            raise RuntimeError("dataset_releases table missing")

    async def unavailable_db():
        yield MissingSchema()

    app = client._transport.app
    app.dependency_overrides[get_db] = unavailable_db
    try:
        response = await client.get("/health/ready")
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 503
    assert response.json()["archive"] is None
    assert "postgres" in response.json()["required_failures"]
