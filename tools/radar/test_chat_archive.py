"""Archive import contract against a disposable PostgreSQL restore and pinned source CSVs."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import os
from datetime import date
from itertools import islice
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
import pytest

from tools.radar.source import load_season


@pytest.fixture
def archive_inputs(tmp_path):
    dsn = os.environ.get("RADAR_ARCHIVE_TEST_DATABASE_URL")
    source = os.environ.get("RADAR_ARCHIVE_TEST_SOURCE")
    if not dsn or not source:
        pytest.skip("Requires the disposable PostgreSQL archive restore and pinned source CSVs")
    url = urlsplit(dsn)
    assert url.scheme == "postgresql" and url.hostname == "127.0.0.1"
    assert url.path == "/knicksiq_rehaul_archive" and not url.query
    source = Path(source)
    for name, index in (("Games.csv", 0), ("TeamStatistics.csv", 0), ("PlayerStatistics.csv", 3)):
        with (source / name).open(newline="", encoding="utf-8-sig") as src:
            with (tmp_path / name).open("w", newline="", encoding="utf-8") as dst:
                reader = csv.reader(src)
                writer = csv.writer(dst)
                writer.writerow(next(reader))
                writer.writerows(
                    row
                    for row in islice(reader, 10_000)
                    if row[index] in {"22600345", "22600161", "22600354", "22600241"}
                )
    return dsn, tmp_path, load_season(tmp_path, "2026-27")


def test_validated_archive_contains_only_completed_knicks_games(archive_inputs):
    from tools.radar.chat_archive import stage_archive

    async def check():
        dsn, source, rows = archive_inputs
        db = await asyncpg.connect(dsn)
        tx = db.transaction()
        await tx.start()
        try:
            active = await db.fetchval("SELECT id FROM dataset_releases WHERE status='active'")
            assert active is not None
            historical = await db.fetchrow("SELECT * FROM players WHERE nba_player_id=1628973")
            assert historical is not None
            version = await stage_archive(
                db, "2026-27", rows, [], source, "radar-1", {"kaggle_version": 576}
            )
            assert version == await stage_archive(
                db, "2026-27", list(reversed(rows)), [], source, "radar-2", {"kaggle_version": 577}
            )
            release = await db.fetchrow("SELECT * FROM dataset_releases WHERE version=$1", version)
            assert release is not None
            assert release["status"] == "staged" and release["validation_passed"]
            manifest = release["manifest_json"]
            assert hashlib.sha256(manifest.encode()).hexdigest() == release["manifest_sha256"]
            assert set(json.loads(manifest)["expected_game_ids"]) == {
                "0022600345",
                "0022600241",
                "0022600161",
            }
            assert active == await db.fetchval(
                "SELECT id FROM dataset_releases WHERE status='active'"
            )
            assert historical == await db.fetchrow(
                "SELECT * FROM players WHERE nba_player_id=1628973"
            )
            games = await db.fetch(
                """SELECT nba_game_id, game_date, home_team_id, away_team_id, home_score,
                          away_score, status::text
                   FROM games WHERE release_id=$1 ORDER BY game_date""",
                release["id"],
            )
            assert [row["nba_game_id"] for row in games] == [
                "0022600161",
                "0022600241",
                "0022600345",
            ]
            assert tuple(games[0])[1:] == (date(2026, 11, 2), "NYK", "BKN", 103, 90, "final")
            assert tuple(games[-1])[1:] == (date(2026, 12, 12), "MIA", "NYK", 104, 98, "final")
            player = await db.fetchrow(
                """SELECT s.player_id, s.minutes, s.points, s.plus_minus, s.starter, s.position
                   FROM player_game_stats s
                   JOIN games g ON g.id=s.game_id AND g.release_id=s.release_id
                   WHERE g.release_id=$1 AND g.nba_game_id='0022600345' AND s.player_id=$2""",
                release["id"],
                historical["id"],
            )
            assert player is not None
            assert tuple(player) == (historical["id"], 36.55, 24, -10, True, "G")
            teams = await db.fetch(
                """SELECT s.team_id, s.points, s.plus_minus FROM team_game_stats s
                   JOIN games g ON g.id=s.game_id AND g.release_id=s.release_id
                   WHERE g.release_id=$1 AND g.nba_game_id='0022600345' ORDER BY s.team_id""",
                release["id"],
            )
            assert list(map(tuple, teams)) == [("MIA", 104, 6), ("NYK", 98, -6)]
            assert (
                await db.fetchval("SELECT count(*) FROM reports WHERE release_id=$1", release["id"])
                == 0
            )
        finally:
            await tx.rollback()
            await db.close()

    asyncio.run(check())


@pytest.mark.parametrize(
    "corruption", ["missing_player", "false_score", "false_minutes", "wrong_date"]
)
def test_inconsistent_box_data_cannot_stage(archive_inputs, corruption):
    from tools.radar.chat_archive import stage_archive

    async def check():
        dsn, source, rows = archive_inputs
        if corruption == "missing_player":
            rows = [r for r in rows if (r["game_id"], r["entity_id"]) != ("0022600345", "1628973")]
        else:
            row = next(r for r in rows if r["game_id"] == "0022600345" and r["entity_id"] == "NYK")
            field, value = {
                "false_score": ("points", 99),
                "false_minutes": ("minutes", 265.0),
                "wrong_date": ("game_date", "2026-12-13"),
            }[corruption]
            row[field] = value
        db = await asyncpg.connect(dsn)
        tx = db.transaction()
        await tx.start()
        try:
            before = await db.fetchval("SELECT count(*) FROM dataset_releases")
            with pytest.raises(ValueError, match="0022600345"):
                async with db.transaction():
                    await stage_archive(db, "2026-27", rows, [], source, "bad", {})
            assert await db.fetchval("SELECT count(*) FROM dataset_releases") == before
        finally:
            await tx.rollback()
            await db.close()

    asyncio.run(check())
