"""Tests for worker CLI argument parsing."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest
from app.core.db import AsyncSessionLocal
from app.core.seed_loader import seed_all, seed_teams
from app.models.game import Game
from worker_app import cli
from worker_app.cli import _cache_season_parser


def test_cache_season_parser_accepts_demo_ready_flags():
    args = _cache_season_parser().parse_args(
        [
            "--team",
            "NYK",
            "--season",
            "2025-26",
            "--include-playoffs",
            "--demo-ready",
        ]
    )

    assert args.team == "NYK"
    assert args.season == "2025-26"
    assert args.include_playoffs is True
    assert args.demo_ready is True


async def test_demo_ready_cache_marks_all_cached_games_analysis_ready(worker_db):
    async with AsyncSessionLocal() as db:
        await seed_all(db)

    result = await cli._cache_season("NYK", "2025-26", True, demo_ready=True)

    assert result["ready"] is True
    assert result["total_games"] > 0
    assert result["analysis_ready"] == result["total_games"]
    assert result["summary_only"] == 0
    assert result["events_ready"] == 0
    assert result["failed_games"] == []


async def test_demo_ready_cache_requires_live_source_outside_test_mode(monkeypatch):
    monkeypatch.setattr(
        cli,
        "get_settings",
        lambda: SimpleNamespace(test_mode=False, data_source="static"),
    )

    with pytest.raises(ValueError, match="NBA_DATA_SOURCE=nba_api"):
        await cli._cache_season("NYK", "2025-26", True, demo_ready=True)


async def test_demo_ready_cache_fails_gate_when_cached_game_has_no_events(worker_db, monkeypatch):
    async with AsyncSessionLocal() as db:
        await seed_teams(db)
        db.add(
            Game(
                nba_game_id="0099900001",
                season="2025-26",
                game_date=date(2026, 1, 1),
                home_team_id="NYK",
                away_team_id="BOS",
                home_score=99,
                away_score=98,
                status="final",
                season_type="regular",
                data_status="summary_only",
            )
        )
        await db.commit()

    async def fake_ingest_games(**kwargs):
        return {
            "inserted_game_ids": [],
            "skipped_nba_game_ids": ["0099900001"],
            "seasons_processed": [kwargs["season"]],
            "include_playoffs": kwargs["include_playoffs"],
        }

    async def fake_ingest_game_detail(**kwargs):
        raise ValueError("No source data for 0099900001")

    monkeypatch.setattr(cli, "ingest_games", fake_ingest_games)
    monkeypatch.setattr(cli, "ingest_game_detail", fake_ingest_game_detail)

    result = await cli._cache_season("NYK", "2025-26", True, demo_ready=True)

    assert result["ready"] is False
    assert result["summary_only"] == 1
    assert result["analysis_ready"] == 0
    assert result["failed_games"]
