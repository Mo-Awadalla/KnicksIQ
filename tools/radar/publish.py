"""Publish the SQL rows and projection pointer together after staging the inactive index."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from datetime import date
from itertools import chain
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import asyncpg
from qdrant_client import QdrantClient

from tools.radar.chat_archive import stage_archive
from tools.radar.index import complete_index, stage_index

_STATS = (
    "season game_id game_date phase entity_type entity_id team_id opponent_team_id minutes "
    "points fga fgm fg3a fg3m fta ftm oreb dreb ast tov stl blk pf"
).split()
_MATCHUPS = (
    "season game_id team_id person_id matchup_person_id seconds partial_possessions "
    "points fga fgm fg3a fg3m ast tov"
).split()
_TABLES = ("game_stats", "knicks_matchups", "knicks_pbp", "embedding_models")


def encode(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(*groups: list[Any]) -> str:
    digest = hashlib.sha256()
    for group in groups:
        for item in group:
            digest.update(encode(item).encode() + b"\n")
    return digest.hexdigest()


def endpoints(remote: bool) -> tuple[str, QdrantClient]:
    db = os.environ["RADAR_DATABASE_URL"]
    url = os.environ["RADAR_QDRANT_URL"]
    local = {"127.0.0.1", "localhost", "::1"}
    if remote:
        if (
            urlsplit(url).scheme != "https"
            or not os.getenv("RADAR_QDRANT_API_KEY")
            or urlsplit(db).scheme not in {"postgresql", "postgres"}
        ):
            raise ValueError("Remote publishing requires authenticated TLS endpoints")
    elif urlsplit(db).hostname not in local or urlsplit(url).hostname not in local:
        raise ValueError("Offline publishing requires loopback services")
    return db, QdrantClient(
        url=url, api_key=os.getenv("RADAR_QDRANT_API_KEY") if remote else None, timeout=30
    )


async def _archive_version(
    db: asyncpg.Connection, season: str, rows: list[dict[str, Any]]
) -> str | None:
    if not await db.fetchval("SELECT to_regclass('public.dataset_releases') IS NOT NULL"):
        return None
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


async def _publish_chat(
    db: asyncpg.Connection,
    source: Path,
    season: str,
    rows: list[dict[str, Any]],
    events: list[tuple[Any, ...]],
    generation: str,
    metadata: dict[str, Any],
) -> tuple[str, bool]:
    previous = await db.fetchrow(
        "SELECT id,version,season FROM public.dataset_releases WHERE status='active'"
    )
    if not previous or previous["season"] > season:
        raise ValueError("Missing active archive or attempted season regression")
    version = await stage_archive(db, season, rows, events, source, generation, metadata)
    if previous["version"] == version:
        return version, False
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
    await db.execute(
        "UPDATE public.dataset_releases SET status='superseded' WHERE id=$1", previous["id"]
    )
    await db.execute(
        "UPDATE public.dataset_releases SET status='active',activated_at=now() WHERE id=$1", target
    )
    if await _archive_version(db, season, rows) != version:
        raise ValueError("Public archive and radar input disagree")
    return version, True


async def publish(
    season: str,
    rows: list[dict[str, Any]],
    matchups: list[dict[str, Any]],
    events: list[tuple[Any, ...]],
    models: list[dict[str, Any]],
    profiles: list[dict[str, Any]],
    metadata: dict[str, Any],
    *,
    remote: bool,
    chat_source: Path | None = None,
) -> dict[str, Any]:
    if {m["side"] for m in models} != {"player", "offense", "defense"} or len(models) != 3:
        raise ValueError("A complete generation requires all three models")
    size = models[0]["dimensions"]
    if any(m["season"] != season or m["dimensions"] != size for m in models):
        raise ValueError("Season or dimension mismatch")
    if any(r["season"] != season for r in chain(profiles, matchups)):
        raise ValueError("Foreign season")
    if any(r["season"] != season for r in rows):
        raise ValueError("Foreign box score season")
    games = {r["game_id"] for r in rows if r["entity_type"] == "team" and r["team_id"] == "NYK"}
    if (
        not games
        or any(r["game_id"] not in games for r in matchups)
        or any(e[0] != season or e[1] not in games for e in events)
    ):
        raise ValueError("Only Knicks game details may be published")
    generation = fingerprint(rows, matchups, events, models, profiles)
    metadata = {
        **metadata,
        "games": len({r["game_id"] for r in rows}),
        "through": max(str(r["game_date"]) for r in rows),
        "knicks_games": len(games),
        "pbp_games": len({e[1] for e in events}),
        "matchup_games": len({r["game_id"] for r in matchups}),
        "profiles": len(profiles),
        "rows": len(rows),
        "dimensions": size,
    }
    dsn, client = endpoints(remote)
    db = await asyncpg.connect(dsn, ssl="verify-full" if remote else None)
    try:
        async with db.transaction():
            if chat_source:
                await db.execute(
                    "SELECT pg_advisory_xact_lock(hashtext('knicksiq:active-release'))"
                )
            await db.execute("SELECT pg_advisory_xact_lock(19779, 1427)")
            if not (chat_source and remote):
                await db.execute(Path(__file__).with_name("schema.sql").read_text())
            previous = await db.fetchrow(
                "SELECT generation,collection,metadata FROM radar.embedding_models "
                "WHERE season=$1 AND side='player'",
                season,
            )
            if (
                remote
                and await db.fetchval("SELECT pg_database_size(current_database())") > 850_000_000
            ):
                raise ValueError("Insufficient SQL storage headroom for staging a season")
            published = False
            if chat_source:
                version, published = await _publish_chat(
                    db, chat_source, season, rows, events, generation, metadata
                )
                missing = await db.fetch(
                    """SELECT g.nba_game_id FROM games g
                       JOIN dataset_releases d ON d.id=g.release_id
                       WHERE d.version=$1 AND g.data_status='summary_only'
                       ORDER BY g.game_date""",
                    version,
                )
                metadata["summary_only"] = [r["nba_game_id"] for r in missing]
                metadata["verified_play_games"] = len(games) - len(missing)
            else:
                version = await _archive_version(db, season, rows)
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
                    for key in ("through", "games", "pbp_games", "matchup_games", "kaggle_version")
                ):
                    raise ValueError("Refusing to replace a newer or more complete snapshot")
                if previous["generation"] == generation and await asyncio.to_thread(
                    complete_index, client, previous["collection"], generation, len(profiles)
                ):
                    await db.execute(
                        "UPDATE radar.embedding_models SET archive_version=$2 "
                        "WHERE season=$1 AND archive_version IS DISTINCT FROM $2",
                        season,
                        version,
                    )
                    return {**report, "collection": previous["collection"], "changed": published}
            slot = "b" if previous and previous["collection"].endswith("_a") else "a"
            collection = f"nba_stat_profiles_{season[:4]}_{size}_{slot}"
            await asyncio.to_thread(stage_index, client, collection, generation, profiles, size)
            for table in _TABLES:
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
            await db.copy_records_to_table(
                "knicks_matchups",
                schema_name="radar",
                columns=_MATCHUPS,
                records=(tuple(r[k] for k in _MATCHUPS) for r in matchups),
            )
            await db.copy_records_to_table("knicks_pbp", schema_name="radar", records=events)
            await db.executemany(
                "INSERT INTO radar.embedding_models VALUES($1,$2,$3,$4,$5,$6,$7)",
                [
                    (
                        season,
                        m["side"],
                        generation,
                        collection,
                        version,
                        encode(m),
                        encode(metadata),
                    )
                    for m in models
                ],
            )
            used = await db.fetchval("""SELECT sum(pg_total_relation_size(oid)) FROM pg_class
                WHERE relnamespace='radar'::regnamespace AND relkind='r'""")
            if used > 400_000_000:
                raise ValueError("Radar SQL storage budget exceeded")
            return {**report, "collection": collection, "changed": True, "sql_bytes": int(used)}
    finally:
        await db.close()
        client.close()
