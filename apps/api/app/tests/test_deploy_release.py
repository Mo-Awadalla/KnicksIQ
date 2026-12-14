import json

import pytest
from app.services.deploy_release import deploy


def test_failed_second_service_restores_both_attempted_services():
    record = {
        "tested_commit": "a" * 40,
        "services": {
            "api": {"id": "api", "url": "https://api.example"},
            "web": {"id": "web", "url": "https://web.example"},
        },
        "rollback": {
            "api_deployment": "old-api",
            "web_deployment": "old-web",
            "data_version": "v1",
            "qdrant_aliases": {"games": "games-v1"},
        },
        "deployments": {},
    }
    calls = []

    def request(path, payload):
        calls.append((path, payload))
        if "?limit=" in path:
            return []
        if path == "services/web/deploys":
            raise RuntimeError("Uncertain network outcome")
        return {"id": "new-api" if path.endswith("/deploys") else "rollback"}

    with pytest.raises(RuntimeError, match="Promotion stopped"):
        deploy(
            record,
            lambda _: None,
            request=request,
            wait=lambda *_: {"commit": {"id": "a" * 40}},
            smoke_check=lambda *_: None,
        )
    assert [path for path, _ in calls if path.endswith("/rollback")] == [
        "services/web/rollback",
        "services/api/rollback",
    ]
    assert record["rollout"]["status"] == "restored"


def test_restoration_failure_does_not_skip_other_services():
    record = {
        "tested_commit": "a" * 40,
        "services": {
            "api": {"id": "api", "url": "https://api.example"},
            "web": {"id": "web", "url": "https://web.example"},
        },
        "rollback": {
            "api_deployment": "old-api",
            "web_deployment": "old-web",
            "data_version": "v1",
            "qdrant_aliases": {"games": "v1"},
        },
        "deployments": {},
    }
    restored = []

    def request(path, payload):
        if "?limit=" in path:
            return []
        if path.endswith("/rollback"):
            restored.append(path)
            if "/web/" in path:
                raise RuntimeError("Restoration unavailable")
        return {"id": "deployment"}

    def fail_smoke(*_):
        raise RuntimeError("Smoke failed")

    with pytest.raises(RuntimeError, match="Promotion stopped"):
        deploy(
            record,
            lambda _: None,
            request=request,
            wait=lambda *_: {"commit": {"id": "a" * 40}},
            smoke_check=fail_smoke,
        )
    assert restored == ["services/web/rollback", "services/api/rollback"]
    assert record["rollout"]["status"] == "restoration_failed"


def test_interrupted_publication_persists_the_attempted_component_before_io(tmp_path):
    record = {
        "tested_commit": "a" * 40,
        "services": {
            "api": {"id": "api", "url": "https://api.example"},
            "web": {"id": "web", "url": "https://web.example"},
        },
        "rollback": {
            "api_deployment": "old-api",
            "web_deployment": "old-web",
            "data_version": "v1",
            "qdrant_aliases": {},
        },
        "deployments": {},
    }
    path = tmp_path / "rollout.json"

    def interrupted_request(*_):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        deploy(
            record, lambda value: path.write_text(json.dumps(value)), request=interrupted_request
        )
    persisted = json.loads(path.read_text())
    assert persisted["rollout"]["status"] == "starting"
    assert persisted["rollout"]["attempted_components"] == ["api"]


RETIRED = ("/games", "/players", "/teams", "/reports", "/analysis", "/api/games", "/api/reports")


def _hosted(overrides=None):
    responses = {
        "https://api.example/health/live": (200, "application/json", b'{"status":"ok"}'),
        "https://api.example/health/ready": (
            200,
            "application/json",
            b'{"status":"ready","data_version":"v2"}',
        ),
        "https://web.example/": (200, "text/html; charset=utf-8", b"<!doctype html><div id=root>"),
        **{
            "https://api.example" + path: (404, "application/json", b'{"detail":"Not Found"}')
            for path in RETIRED
        },
    }
    responses.update(overrides or {})
    requested = []

    def fetch(url):
        requested.append(url)
        return responses[url]

    return fetch, requested


def test_smoke_covers_api_readiness_retired_routes_and_the_web_app():
    from app.services.deploy_release import smoke

    fetch, requested = _hosted()
    smoke("https://api.example/", "https://web.example", "v2", fetch=fetch)
    assert set(requested) == {
        "https://api.example/health/live",
        "https://api.example/health/ready",
        "https://web.example/",
        *("https://api.example" + path for path in RETIRED),
    }


@pytest.mark.parametrize(
    "overrides",
    [
        {"https://web.example/": (503, "text/html", b"unavailable")},
        {"https://web.example/": (200, "application/json", b"{}")},
        {"https://api.example/health/live": (503, "application/json", b'{"status":"unavailable"}')},
        {"https://api.example/health/ready": (503, "application/json", b'{"data_version":"v2"}')},
        {"https://api.example/health/ready": (200, "application/json", b'{"data_version":"v1"}')},
        {"https://api.example/games": (200, "application/json", b"[]")},
        {"https://api.example/api/reports": (301, "text/html", b"")},
    ],
)
def test_smoke_fails_closed_for_either_service(overrides):
    from app.services.deploy_release import smoke

    fetch, _ = _hosted(overrides)
    with pytest.raises(RuntimeError):
        smoke("https://api.example", "https://web.example", "v2", fetch=fetch)
