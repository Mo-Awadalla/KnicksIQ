import json

import pytest
from app.services.deploy_release import deploy, ready_version, smoke

LIVE = "2026-27.before"
READY = "https://api.example/health/ready"
CHAT = {"store": "ok", "provider": "configured"}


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
            LIVE,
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
            LIVE,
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
        },
        "deployments": {},
    }
    path = tmp_path / "rollout.json"

    def interrupted_request(*_):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        deploy(
            record,
            lambda value: path.write_text(json.dumps(value)),
            LIVE,
            request=interrupted_request,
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
            json.dumps({"status": "ready", "data_version": "2026-27.after", "chat": CHAT}).encode(),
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
    fetch, requested = _hosted()
    smoke("https://api.example/", "https://web.example", LIVE, fetch=fetch)
    assert set(requested) == {
        "https://api.example/health/live",
        "https://api.example/health/ready",
        "https://web.example/",
        *("https://api.example" + path for path in RETIRED),
    }


@pytest.mark.parametrize(
    "overrides",
    [
        {READY: (200, "application/json", b'{"data_version":null}')},
        {READY: (200, "application/json", b'{"data_version":"2026-27.after"}')},
        *[
            {
                READY: (
                    200,
                    "application/json",
                    json.dumps({"data_version": LIVE, "chat": chat}).encode(),
                )
            }
            for chat in ({**CHAT, "store": "unavailable"}, {**CHAT, "provider": "disabled"})
        ],
        {"https://web.example/": (503, "text/html", b"unavailable")},
        {"https://web.example/": (200, "application/json", b"{}")},
        {"https://api.example/health/live": (503, "application/json", b'{"status":"unavailable"}')},
        {READY: (503, "application/json", b'{"data_version":"2026-27.after"}')},
        {READY: (200, "application/json", b'{"data_version":"2025-26.old"}')},
        {"https://api.example/games": (200, "application/json", b"[]")},
        {"https://api.example/api/reports": (301, "text/html", b"")},
    ],
)
def test_smoke_fails_closed_for_either_service(overrides):
    fetch, _ = _hosted(overrides)
    with pytest.raises(RuntimeError):
        smoke("https://api.example", "https://web.example", LIVE, fetch=fetch)


def _record(**extra):
    return {
        "tested_commit": "a" * 40,
        "services": {
            "api": {"id": "api", "url": "https://api.example"},
            "web": {"id": "web", "url": "https://web.example"},
        },
        "rollback": {"api_deployment": "old-api", "web_deployment": "old-web"},
        "deployments": {},
        **extra,
    }


def _rollout(record, version):
    """Run the real smoke check against the hosted responses seen after the deploy."""
    fetch, _ = _hosted(
        {
            "https://api.example/health/ready": (
                200,
                "application/json",
                json.dumps({"data_version": version, "chat": CHAT}).encode(),
            )
        }
    )
    calls = []

    def request(path, payload):
        calls.append(path)
        return [] if "?limit=" in path else {"id": "deployment"}

    deploy(
        record,
        lambda _: None,
        LIVE,
        request=request,
        wait=lambda *_: {"commit": {"id": "a" * 40}},
        smoke_check=lambda *args: smoke(*args, fetch=fetch),
    )
    return calls


@pytest.mark.parametrize("version", [LIVE, "2026-27.published-mid-deploy", "2027-28.first"])
def test_nightly_data_published_during_a_deploy_does_not_roll_back_the_code(version):
    record = _record()
    assert _rollout(record, version) == ["services/api/deploys", "services/web/deploys"]
    assert record["rollout"]["status"] == "live"
    assert record["rollout"]["data_version_before"] == LIVE


def test_an_earlier_season_after_a_deploy_restores_the_application():
    record = _record()
    with pytest.raises(RuntimeError, match="Promotion stopped"):
        _rollout(record, "2025-26.20260928.1")
    assert record["rollout"]["status"] == "restored"


def test_a_record_naming_an_archive_cannot_change_live_data():
    record = _record(
        candidate={"data_version": "2025-26.20260928.1", "aliases": {"knicks_games": "old"}},
        evaluation_archive={"data_version": "2025-26.20260928.1"},
    )
    _rollout(record, LIVE)
    assert record["rollout"]["attempted_components"] == ["api", "web"]


@pytest.mark.parametrize(
    "response",
    [
        (503, "application/json", b'{"data_version":"2026-27.before"}'),
        (200, "application/json", b'{"data_version":null}'),
        (200, "text/html", b"<html>"),
    ],
)
def test_an_unready_live_api_stops_before_any_deploy(response):
    with pytest.raises(RuntimeError):
        ready_version("https://api.example/", fetch=lambda _: response)
