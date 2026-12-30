"""Publish completed Knicks games to the chat archive with the league box scores behind them."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import asyncpg
from app.services.releases import activate_locked_release, lock_release_activation

from tools.radar.chat_archive import stage_archive

_STATS = (
    "season game_id game_date phase entity_type entity_id team_id opponent_team_id minutes "
    "points fga fgm fg3a fg3m fta ftm oreb dreb ast tov stl blk pf"
).split()


def encode(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(*groups: list[Any]) -> str:
    digest = hashlib.sha256()
    for group in groups:
        for item in group:
            digest.update(encode(item).encode() + b"\n")
    return digest.hexdigest()


def database_url(remote: bool) -> str:
    url = os.environ["RADAR_DATABASE_URL"]
    target = urlsplit(url)
    if remote:
        if target.scheme not in {"postgresql", "postgres"}:
            raise ValueError("Remote publishing requires a PostgreSQL endpoint")
    elif target.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("Offline publishing requires a loopback database")
    return url


async def _archive_version(
    db: asyncpg.Connection, season: str, rows: list[dict[str, Any]]
) -> str | None:
    archive = await db.fetch(
        """
        SELECT r.version,g.nba_game_id,g.game_date,g.home_team_id,g.away_team_id,
               g.home_score,g.away_score
        FROM public.dataset_releases r JOIN public.games g ON g.release_id=r.id
        WHERE r.status='active' AND r.validation_passed AND r.season=$1
          AND g.status='final' AND g.season_type='regular'
          AND 'NYK' IN (g.home_team_id,g.away_team_id)
    """,
        season,
    )
    if not archive:
        return None
    actual = {
        (r["game_id"], r["team_id"]): (r["game_date"], r["points"])
        for r in rows
        if r["entity_type"] == "team"
        and r["phase"] == "regular"
        and "NYK" in (r["team_id"], r["opponent_team_id"])
    }
    expected = {
        (r["nba_game_id"], r[side + "_team_id"]): (str(r["game_date"]), r[side + "_score"])
        for r in archive
        for side in ("home", "away")
    }
    if actual != expected:
        return None
    players = await db.fetch(
        """
        SELECT g.nba_game_id, p.nba_player_id::text, s.minutes, s.points,
               s.field_goals_attempted, s.field_goals_made, s.three_pointers_attempted,
               s.three_pointers_made, s.free_throws_attempted, s.free_throws_made,
               s.offensive_rebounds, s.defensive_rebounds, s.assists, s.turnovers,
               s.steals, s.blocks, s.personal_fouls
        FROM public.player_game_stats s
        JOIN public.games g ON g.id=s.game_id AND g.release_id=s.release_id
        JOIN public.players p ON p.id=s.player_id
        JOIN public.dataset_releases r ON r.id=g.release_id
        WHERE r.version=$1 AND g.status='final' AND g.season_type='regular'
          AND s.team_id='NYK' AND s.minutes>0
        """,
        archive[0]["version"],
    )
    observed = {
        (row["game_id"], row["entity_id"]): row
        for row in rows
        if row["phase"] == "regular" and row["entity_type"] == "player" and row["team_id"] == "NYK"
    }
    if not players or len(players) != len(observed):
        return None
    for record in players:
        row = observed.get((record[0], record[1]))
        if row is None or abs(row["minutes"] - record[2]) > 0.0001:
            return None
        if record[3:] != tuple(row[k] for k in _STATS[_STATS.index("points") :]):
            return None
    return archive[0]["version"]


async def _activate_chat(
    db: asyncpg.Connection, season: str, version: str, rows: list[dict[str, Any]]
) -> bool:
    previous = await db.fetchrow(
        "SELECT id,version,season FROM public.dataset_releases WHERE status='active'"
    )
    if not previous or previous["season"] > season:
        raise ValueError("Missing active archive or attempted season regression")
    if previous["version"] == version:
        return await activate_locked_release(db, previous["id"])
    target = await db.fetchval(
        "SELECT id FROM public.dataset_releases WHERE version=$1 AND validation_passed "
        "AND season=$2 AND status='staged'",
        version,
        season,
    )
    if target is None:
        raise ValueError("Refusing to republish a retired archive")
    if previous["season"] == season and await db.fetchval(
        """
        SELECT EXISTS (
            SELECT FROM public.games old
            LEFT JOIN public.games fresh ON fresh.nba_game_id=old.nba_game_id
                AND fresh.release_id=$2
            WHERE old.release_id=$1 AND (fresh.id IS NULL OR
                (old.data_status='events_ready' AND fresh.data_status!='events_ready'))
        )
        """,
        previous["id"],
        target,
    ):
        raise ValueError("A completed game or verified play feed disappeared")
    await activate_locked_release(db, target)
    if await _archive_version(db, season, rows) != version:
        raise ValueError("Public archive and radar input disagree")
    return True


async def publish(
    season: str,
    rows: list[dict[str, Any]],
    events: list[tuple[Any, ...]],
    metadata: dict[str, Any],
    *,
    remote: bool,
    source: Path,
) -> dict[str, Any]:
    if any(r["season"] != season for r in rows):
        raise ValueError("Foreign box score season")
    games = {r["game_id"] for r in rows if r["entity_type"] == "team" and r["team_id"] == "NYK"}
    if not games or any(e[0] != season or e[1] not in games for e in events):
        raise ValueError("Only Knicks game details may be published")
    generation = fingerprint(rows, events)
    metadata = {
        **metadata,
        "games": len({r["game_id"] for r in rows}),
        "through": max(str(r["game_date"]) for r in rows),
        "knicks_games": len(games),
        "pbp_games": len({e[1] for e in events}),
        "rows": len(rows),
    }
    db = await asyncpg.connect(database_url(remote), ssl="verify-full" if remote else None)
    try:
        async with db.transaction():
            await lock_release_activation(db)
            await db.execute("SELECT pg_advisory_xact_lock(19779, 1427)")
            # A provisioned archive needs only the nightly role, including in local rehearsals.
            if not remote and not await db.fetchval("SELECT to_regclass('radar.embedding_models')"):
                await db.execute(Path(__file__).with_name("schema.sql").read_text())
            previous = await db.fetchrow(
                "SELECT generation,metadata FROM radar.embedding_models "
                "WHERE season=$1 AND side='player'",
                season,
            )
            if (
                remote
                and await db.fetchval("SELECT pg_database_size(current_database())") > 850_000_000
            ):
                raise ValueError("Insufficient SQL storage headroom for staging a season")
            version = await stage_archive(db, season, rows, events, source, generation, metadata)
            published = await _activate_chat(db, season, version, rows)
            missing = await db.fetch(
                """SELECT g.nba_game_id FROM games g
                   JOIN dataset_releases d ON d.id=g.release_id
                   WHERE d.version=$1 AND g.data_status='summary_only'
                   ORDER BY g.game_date""",
                version,
            )
            metadata["summary_only"] = [r["nba_game_id"] for r in missing]
            metadata["verified_play_games"] = len(games) - len(missing)
            report = {
                **metadata,
                "season": season,
                "generation": generation,
                "archive_version": version,
            }
            if previous:
                old = json.loads(previous["metadata"])
                if any(
                    metadata[key] < old[key]
                    for key in ("through", "games", "pbp_games", "kaggle_version")
                ):
                    raise ValueError("Refusing to replace a newer or more complete snapshot")
                if previous["generation"] == generation:
                    await db.execute(
                        "UPDATE radar.embedding_models SET archive_version=$2 "
                        "WHERE season=$1 AND archive_version IS DISTINCT FROM $2",
                        season,
                        version,
                    )
                    return {**report, "changed": published}
            for table in ("game_stats", "embedding_models"):
                await db.execute(f"DELETE FROM radar.{table} WHERE season=$1", season)
            await db.copy_records_to_table(
                "game_stats",
                schema_name="radar",
                columns=_STATS,
                records=(
                    tuple(date.fromisoformat(r[k]) if k == "game_date" else r[k] for k in _STATS)
                    for r in rows
                ),
            )
            # Chat trusts league box scores only while this row names the active archive.
            # The side, collection and model columns belong to retired profiles; the
            # deployed table still requires them.
            await db.execute(
                """INSERT INTO radar.embedding_models
                     (season,side,generation,collection,archive_version,model,metadata)
                   VALUES ($1,'player',$2,'',$3,'{}',$4)""",
                season,
                generation,
                version,
                encode(metadata),
            )
            used = await db.fetchval("""SELECT sum(pg_total_relation_size(oid)) FROM pg_class
                WHERE relnamespace='radar'::regnamespace AND relkind='r'""")
            if used > 400_000_000:
                raise ValueError("Radar SQL storage budget exceeded")
            return {**report, "changed": True, "sql_bytes": int(used)}
    finally:
        await db.close()
