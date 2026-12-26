"""Manual Render deployment of a gated commit with coordinated restoration.

No network mutation occurs before the evidence gate and rollback snapshot match.
Only the API and web services change. The nightly publisher owns live season data.
"""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from app.services.release_evidence import validate_record


def render_request(path: str, payload: dict | None = None) -> Any:
    request = urllib.request.Request(
        "https://api.render.com/v1/" + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={
            "Authorization": "Bearer " + os.environ["RENDER_API_KEY"],
            "Content-Type": "application/json",
        },
        method="POST" if payload is not None else "GET",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def wait_deploy(service: str, deployment: str) -> dict:
    deadline = time.monotonic() + 1200
    while time.monotonic() < deadline:
        value = render_request(f"services/{service}/deploys/{deployment}")
        if value["status"] == "live":
            return value
        if value["status"] in {"build_failed", "update_failed", "canceled", "deactivated"}:
            raise RuntimeError(f"Deployment {deployment} failed")
        time.sleep(5)
    raise TimeoutError(f"Deployment {deployment} did not become live")


RETIRED_API_PATHS = (
    "/games",
    "/players",
    "/teams",
    "/reports",
    "/analysis",
    "/api/games",
    "/api/reports",
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def fetch(url: str) -> tuple[int, str, bytes]:
    """Return the first response as served; redirects and errors are statuses, not hops."""
    request = urllib.request.Request(url, headers={"User-Agent": "KnicksIQ-Release-Check/1.0"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=60) as response:
            return response.status, response.headers.get("Content-Type", ""), response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers.get("Content-Type", ""), error.read()


def ready_version(api_url: str, fetch=fetch, *, require_chat: bool = False) -> str:
    """An older release can lack the chat probe. A new deployment must pass it."""
    status, _, body = fetch(api_url.rstrip("/") + "/health/ready")
    try:
        result = json.loads(body) if status == 200 else None
    except ValueError:
        result = None
    if not isinstance(result, dict):
        raise RuntimeError("API is not ready on an active archive")
    version = result.get("data_version")
    if not isinstance(version, str) or not version:
        raise RuntimeError("API is not ready on an active archive")
    if require_chat:
        chat = result.get("chat")
        if (
            not isinstance(chat, dict)
            or chat.get("store") != "ok"
            or chat.get("provider") != "configured"
        ):
            raise RuntimeError("Chat storage or provider configuration is unavailable")
    return version


def smoke(api_url: str, web_url: str, version_before: str, fetch=fetch) -> None:
    """Both promoted services must serve: API ready, chat shell, no archive routes.

    A nightly publish can replace the archive during a deploy, so a new version is valid.
    An earlier season is not: versions start with their season, such as `2026-27.`.
    """
    api = api_url.rstrip("/")
    if fetch(api + "/health/live")[0] != 200:
        raise RuntimeError("Deployed API is not live")
    if ready_version(api, fetch, require_chat=True).split(".")[0] < version_before.split(".")[0]:
        raise RuntimeError("Deployed API serves an earlier season than before the deploy")
    for path in RETIRED_API_PATHS:
        if fetch(api + path)[0] not in {404, 405, 410}:
            raise RuntimeError(f"Retired API route {path} is still served")
    status, content_type, _ = fetch(web_url.rstrip("/") + "/")
    if status != 200 or not content_type.startswith("text/html"):
        raise RuntimeError("Deployed web app does not serve the chat page")


def deploy(
    record: dict,
    save,
    version_before: str,
    request=render_request,
    wait=wait_deploy,
    smoke_check=smoke,
) -> None:
    services = record["services"]
    rollback = record["rollback"]
    changed: list[str] = []
    record["rollout"] = {
        "status": "starting",
        "data_version_before": version_before,
        "attempted_components": changed,
        "restoration_failures": [],
    }
    try:
        for name in ("api", "web"):
            changed.append(name)  # Record uncertain network outcomes before issuing mutations.
            save(record)
            value = request(
                f"services/{services[name]['id']}/deploys", {"commitId": record["tested_commit"]}
            )
            record["deployments"][name] = value["id"]
            save(record)
            deployed = wait(services[name]["id"], value["id"])
            if deployed.get("commit", {}).get("id") != record["tested_commit"]:
                raise RuntimeError("Render deployed a different commit")
        smoke_check(services["api"]["url"], services["web"]["url"], version_before)
        record["rollout"]["status"] = "live"
        save(record)
    except Exception as exc:
        record["rollout"]["status"] = "restoring"
        record["rollout"]["failure_type"] = type(exc).__name__
        save(record)
        for component in reversed(changed):
            try:
                # A timed-out create request may still be building remotely. Cancel
                # all in-flight attempts for this tested commit before restoration.
                try:
                    attempts = request(
                        f"services/{services[component]['id']}/deploys?limit=20", None
                    )
                    for attempt in attempts:
                        deployment = attempt["deploy"]
                        if deployment.get("commit", {}).get("id") == record[
                            "tested_commit"
                        ] and deployment["status"] in {
                            "created",
                            "build_in_progress",
                            "pre_deploy_in_progress",
                            "update_in_progress",
                            "queued",
                        }:
                            request(
                                f"services/{services[component]['id']}/deploys/{deployment['id']}/cancel",
                                {},
                            )
                except Exception as cancellation:
                    record["rollout"]["restoration_failures"].append(
                        {
                            "component": component,
                            "stage": "cancel_pending",
                            "error_type": type(cancellation).__name__,
                        }
                    )
                result = request(
                    f"services/{services[component]['id']}/rollback",
                    {"deployId": rollback[component + "_deployment"]},
                )
                wait(services[component]["id"], result["id"])
            except Exception as restoration:
                record["rollout"]["restoration_failures"].append(
                    {
                        "component": component,
                        "error_type": type(restoration).__name__,
                    }
                )
                # Continue restoring other components even when one restoration fails.
            save(record)
        record["rollout"]["status"] = (
            "restoration_failed" if record["rollout"]["restoration_failures"] else "restored"
        )
        save(record)
        raise RuntimeError(
            "Promotion stopped; inspect rollout evidence and alert the owner"
        ) from exc


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path)
    parser.add_argument("--tested-root", type=Path, default=Path.cwd())
    args = parser.parse_args()
    record = json.loads(args.record.read_text())
    failures = validate_record(record, Path.cwd(), tested_root=args.tested_root)
    if failures:
        raise SystemExit("\n".join(failures))
    for name in ("api", "web"):
        service_id = record["services"][name]["id"]
        service = render_request(f"services/{service_id}")
        if service.get("autoDeploy") not in ("no", False):
            raise SystemExit("Automatic deployments must be disabled")
        deployed = render_request(f"services/{service_id}/deploys?limit=20")
        live = [item["deploy"]["id"] for item in deployed if item["deploy"]["status"] == "live"]
        if live != [record["rollback"][name + "_deployment"]]:
            raise SystemExit("Application rollback snapshot is stale")
    version_before = ready_version(record["services"]["api"]["url"])
    deploy(
        record,
        lambda value: args.record.write_text(json.dumps(value, indent=2) + "\n"),
        version_before,
    )


if __name__ == "__main__":
    main()
