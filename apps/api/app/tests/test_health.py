"""Operational health response tests."""

from __future__ import annotations

from types import SimpleNamespace

from app.api import health


async def test_ready_distinguishes_disabled_optional_services(client, monkeypatch):
    settings = SimpleNamespace(
        require_active_release=False,
        test_mode=True,
        is_production=False,
        redis_url=None,
        ai_provider="mock",
        openrouter_api_key=None,
        ai_api_key=None,
    )
    monkeypatch.setattr(health, "get_settings", lambda: settings)

    response = await client.get("/health/ready")

    assert response.status_code == 200
    assert response.json()["archive"] is None
    assert response.json()["optional_dependencies"] == {
        "redis": "disabled",
        "openrouter": "disabled",
    }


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
