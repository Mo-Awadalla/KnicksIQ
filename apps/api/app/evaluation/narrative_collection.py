"""Capture real hybrid archive retrieval without model wording."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import os
import re
import uuid
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.evaluation.narrative_benchmark import (
    PROFILE_SETTINGS,
    NarrativeBenchmark,
    NarrativeCase,
    NarrativeError,
    digest,
    implementation_sha256,
)
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.services.archive_clock import moment_from_question
from app.services.archive_retrieval import (
    RetrievalTrace,
    fuse_archive_evidence,
    ranked_evidence,
    search_archive_lexical,
    search_archive_vectors,
)
from app.services.embeddings import embedding_profile
from app.services.release_bundle import canonical_json

SCHEMA = "narrative-retrieval-observations-v1"
LIMIT = 20
COLLECTION_ORDER = ("games", "box_scores", "reports", "possessions")
# Collections a question asks for by name. A question that names none searches them all.
_REQUESTED = {
    "possessions": re.compile(
        r"\bplay[- ]?by[- ]?play\b|\bpossessions?\b"
        r"|\b(?:(?:an?|one) (?:actual |real |specific |example )?|(?:actual|real|specific) )"
        r"play\b(?![- ]by[- ]play)",
        re.I,
    ),
    "reports": re.compile(r"\b(?:game |written )?reports?\b|\brecaps?\b", re.I),
}


def _loopback(value: str) -> bool:
    host = urlsplit(value).hostname
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


def _verify_profile(benchmark: NarrativeBenchmark) -> None:
    settings = get_settings()
    if settings.ai_provider.lower() not in {"none", "mock", "disabled"}:
        raise NarrativeError("Narrative tool collection must disable model providers")
    if settings.ai_api_key or settings.sentry_dsn:
        raise NarrativeError("Narrative collection must not inherit live credentials")
    if not _loopback(str(settings.db_url)):
        raise NarrativeError("Narrative collection requires an owned loopback database")
    if not settings.qdrant_url or not _loopback(settings.qdrant_url):
        raise NarrativeError("Narrative collection requires owned loopback Qdrant")
    current = {name: getattr(settings, name) for name in PROFILE_SETTINGS}
    if current != benchmark.profile["settings"]:
        raise NarrativeError("Current retrieval settings differ from frozen profile")
    if embedding_profile() != benchmark.profile["query_embedding"]:
        raise NarrativeError("Current embedding weights differ from frozen profile")
    if benchmark.profile.get("implementation_sha256") != implementation_sha256():
        raise NarrativeError("Current retrieval implementation differs from the frozen profile")


def _write(stream: Any, value: dict[str, Any]) -> bytes:
    raw = canonical_json(value) + b"\n"
    stream.write(raw)
    stream.flush()
    os.fsync(stream.fileno())
    return raw


async def _retrieve(db: AsyncSession, case: NarrativeCase, request: dict[str, Any], version: str):
    """Search both indexes for one case and record the ordering actually emitted."""
    filters = dict(request["filters"])
    moment = moment_from_question(case.question, [case.period])
    if moment is not None:
        filters["event_clock"] = moment.as_filter()
    wanted = {name for name, pattern in _REQUESTED.items() if pattern.search(case.question)}
    collections = [name for name in COLLECTION_ORDER if not wanted or name in wanted]
    lexical = await search_archive_lexical(
        db,
        query=case.question,
        collections=collections,
        filters=filters,
        data_version=version,
        limit=LIMIT,
    )
    dense, dense_status = [], "ok"
    errors: tuple[str, ...] = ()
    try:
        dense = await asyncio.to_thread(
            search_archive_vectors,
            queries=[case.question],
            collections=collections,
            filters=filters,
            data_version=version,
            limit=LIMIT,
            candidate_limit=LIMIT,
        )
    except Exception as exc:
        dense_status = "failed"
        errors = (f"dense_search_failed:{type(exc).__name__}",)
    traces: list[RetrievalTrace] = []
    found = fuse_archive_evidence(
        lexical,
        dense,
        limit=LIMIT,
        trace=traces,
        data_version=version,
        request_id=request["request_id"],
        errors=errors,
        dense_status=dense_status,
        lexical_limit=LIMIT,
        dense_limit=LIMIT,
    )
    emitted = [
        item
        for item in found
        if item.metadata.get("data_version") == version
        and item.metadata.get("game_id") == case.game_id
    ]
    if dense_status == "failed":
        status = "incomplete_coverage" if emitted else "dependency_failure"
    else:
        status = "ok" if emitted else "no_matching_results"
    return {
        "status": status,
        "trace": replace(traces[0], selected=ranked_evidence(emitted)).as_trace(),
        "evidence": [
            {
                "evidence_id": f"{version}:{item.evidence_id}",
                "document_id": item.metadata.get("document_id"),
                "point_id": item.metadata.get("point_id"),
                "payload_sha256": item.metadata.get("payload_sha256"),
                "game_id": item.metadata.get("game_id"),
            }
            for item in emitted
        ],
    }


async def collect_narrative(
    benchmark: NarrativeBenchmark,
    db: AsyncSession,
    output: Path,
    *,
    run_id: str | None = None,
) -> dict[str, Any]:
    _verify_profile(benchmark)
    run_id = run_id or uuid.uuid4().hex
    if not run_id or any(character.isspace() for character in run_id):
        raise NarrativeError("Invalid narrative run identity")

    release = (
        await db.execute(
            select(DatasetRelease).where(
                DatasetRelease.version == benchmark.version,
                DatasetRelease.status == "active",
                DatasetRelease.validation_passed.is_(True),
            )
        )
    ).scalar_one()
    output.parent.mkdir(parents=True, exist_ok=True)
    rolling = hashlib.sha256()
    records = 0

    with output.open("xb") as stream:
        _write(
            stream,
            {
                "kind": "manifest",
                "schema": SCHEMA,
                "run_id": run_id,
                "identity_sha256": benchmark.identity_sha256,
                "identity": benchmark.identity,
                "case_ids": [case.id for case in benchmark.cases],
                "paid_wording_requests": 0,
            },
        )
        for case in benchmark.cases:
            request_id = f"narrative-{run_id}-{case.id}"
            request = case.request(request_id)
            try:
                game = (
                    await db.execute(
                        select(Game).where(
                            Game.release_id == release.id,
                            Game.season == case.season,
                            Game.game_date == date.fromisoformat(case.game_date),
                            Game.home_team_id.in_(["NYK", case.opponent_id]),
                            Game.away_team_id.in_(["NYK", case.opponent_id]),
                        )
                    )
                ).scalar_one()
                if game.id != case.game_id or game.nba_game_id != case.nba_game_id:
                    raise NarrativeError("Live SQL game differs from pinned source")
                observed = await _retrieve(db, case, request, release.version)
            except Exception as exc:
                observed = {
                    "status": "dependency_failure",
                    "error_type": type(exc).__name__,
                    "trace": None,
                    "evidence": [],
                }
            record = {
                "kind": "case",
                "schema": SCHEMA,
                "identity_sha256": benchmark.identity_sha256,
                "input": request,
                "input_sha256": digest(request),
                "output": observed,
                "output_sha256": digest(observed),
            }
            rolling.update(_write(stream, record))
            records += 1
        _write(
            stream,
            {
                "kind": "complete",
                "schema": SCHEMA,
                "run_id": run_id,
                "identity_sha256": benchmark.identity_sha256,
                "records": records,
                "records_sha256": rolling.hexdigest(),
            },
        )
    return {
        "schema": SCHEMA,
        "identity_sha256": benchmark.identity_sha256,
        "cases_recorded": records,
        "observations_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
        "paid_wording_requests": 0,
    }
