"""Offline ingestion remains auditable, but cannot be started through the API."""

from __future__ import annotations

import pytest
from app.models.job import Job
from sqlalchemy import select


async def test_development_api_cannot_start_or_inspect_ingestion(client):
    routes = (await client.get("/openapi.json")).json()["paths"]
    assert not any(path.startswith("/jobs/") for path in routes)
    assert (await client.post("/jobs/ingest/games")).status_code == 404
    assert (await client.post("/jobs/ingest/game/1")).status_code == 404


async def test_finished_job_cannot_be_restarted_or_overwritten(db_session, monkeypatch):
    from worker_app.core.config import get_settings
    from worker_app.jobs import create_job
    from worker_app.jobs.ingest_games import ingest_games

    monkeypatch.setattr(get_settings(), "data_source", "static")
    job_id = await create_job("ingest_games", season="2025-26")
    await ingest_games(job_id=job_id, season="2025-26")
    snapshot = select(Job.__table__).where(Job.id == job_id)
    before = (await db_session.execute(snapshot)).one()
    assert before.status == "finished"
    with pytest.raises(ValueError, match="not finished"):
        await ingest_games(job_id=job_id, season="2025-26")
    assert (await db_session.execute(snapshot)).one() == before


async def test_reingest_invalidates_analysis_derived_from_previous_events(db_session, monkeypatch):
    from types import SimpleNamespace

    from app.core.db import AsyncSessionLocal
    from app.models.bad_stretch import BadStretch
    from app.models.scoring_run import ScoringRun
    from worker_app.jobs import create_job
    from worker_app.jobs import ingest_game_detail as detail

    events = [
        {
            "period": 1,
            "clock": f"11:0{index}",
            "team_id": "NYK",
            "event_type": "made_shot",
            "description": "Jalen Brunson makes 2PT jumper",
            "home_score": index * 2,
            "away_score": 0,
        }
        for index in range(1, 4)
    ]
    monkeypatch.setattr(
        detail,
        "get_data_source",
        lambda *args: SimpleNamespace(
            get_game=lambda game_id: {"events": events, "source_name": "revised-feed"}
        ),
    )
    async with AsyncSessionLocal() as db:
        db.add(
            ScoringRun(
                game_id=1,
                team_id="NYK",
                period=1,
                start_sequence=1,
                end_sequence=2,
                start_clock="11:00",
                end_clock="10:00",
                points_for=10,
                points_against=0,
                score_delta=10,
                event_count=2,
                summary="Old scoring run",
            )
        )
        db.add(
            BadStretch(
                game_id=1,
                period=1,
                start_clock="11:00",
                end_clock="10:00",
                score_delta=-9,
                summary="Old turnover stretch",
                likely_causes='["turnovers"]',
            )
        )
        await db.commit()
    job_id = await create_job("ingest_game_detail", game_id=1)
    await detail.ingest_game_detail(job_id=job_id, game_db_id=1)
    # The revised feed has only six unanswered NYK points: neither an impactful
    # eight-point run nor an opponent bad stretch qualifies.
    async with AsyncSessionLocal() as db:
        assert (
            not (await db.execute(select(ScoringRun).where(ScoringRun.game_id == 1)))
            .scalars()
            .all()
        )
        assert (
            not (await db.execute(select(BadStretch).where(BadStretch.game_id == 1)))
            .scalars()
            .all()
        )
