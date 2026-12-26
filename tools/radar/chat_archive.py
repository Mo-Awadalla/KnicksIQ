"""Stage a validated public chat snapshot without changing the active release."""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import date
from pathlib import Path

import asyncpg
from basketball_core import RECONCILED_BOX_SOURCE

from tools.radar.chat_boxes import STAT_COLUMNS, GameBox, archive_boxes
from tools.radar.chat_events import stage_events


def _json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _manifest(
    season: str, boxes: list[GameBox], events: list[tuple], generation: str, metadata: dict
) -> dict:
    digest = hashlib.sha256()
    # Only materialized content determines identity. League data or model changes can
    # change the Radar generation without changing the public Knicks archive.
    for group in (("knicks-archive-v1", season), boxes, events):
        for value in group:
            digest.update(_json(value).encode() + b"\n")
    content_hash = digest.hexdigest()
    return {
        "version": f"{season}.{content_hash[:48]}",
        "season": season,
        "source": RECONCILED_BOX_SOURCE,
        "content_sha256": content_hash,
        "through": boxes[-1].game.day,
        "expected_game_ids": [box.game.nba_id for box in boxes],
        "radar_generation": generation,
        "radar_metadata": metadata,
    }


async def _store_players(db: asyncpg.Connection, boxes: list[GameBox]) -> dict[int, int]:
    names = {p.nba_id: (p.nba_id, p.name, p.team) for box in boxes for p in box.players}
    await db.executemany(
        """INSERT INTO public.players (nba_player_id, full_name, team_id) VALUES ($1,$2,$3)
           ON CONFLICT (nba_player_id) DO NOTHING""",
        (names[key] for key in sorted(names)),
    )
    records = await db.fetch(
        "SELECT nba_player_id,id FROM public.players WHERE nba_player_id=ANY($1::integer[])",
        list(names),
    )
    return {p["nba_player_id"]: p["id"] for p in records}


async def _store_games(
    db: asyncpg.Connection, release_id: int, season: str, boxes: list[GameBox]
) -> dict[str, int]:
    await db.copy_records_to_table(
        "games",
        schema_name="public",
        columns=(
            "release_id",
            "season",
            "nba_game_id",
            "game_date",
            "season_type",
            "home_team_id",
            "away_team_id",
            "home_score",
            "away_score",
            "status",
            "data_status",
            "source_name",
            "source_game_id",
        ),
        records=(
            (
                release_id,
                season,
                g.nba_id,
                date.fromisoformat(g.day),
                g.phase,
                g.home,
                g.away,
                g.home_score,
                g.away_score,
                "final",
                "summary_only",
                RECONCILED_BOX_SOURCE,
                g.nba_id,
            )
            for g, _, _ in boxes
        ),
    )
    records = await db.fetch(
        "SELECT nba_game_id,id FROM public.games WHERE release_id=$1", release_id
    )
    return {g["nba_game_id"]: g["id"] for g in records}


async def stage_archive(
    db: asyncpg.Connection,
    season: str,
    rows: list[dict],
    events: list[tuple],
    source: Path,
    generation: str,
    metadata: dict,
) -> str:
    """Materialize a validated snapshot in the caller's transaction and return its version."""
    if not db.is_in_transaction():
        raise ValueError("Archive staging requires a caller transaction")
    boxes = await asyncio.to_thread(archive_boxes, source, season, rows)
    expected = {box.game.nba_id for box in boxes}
    if any(event[0] != season or event[1] not in expected for event in events):
        raise ValueError("Cannot stage events outside the archive's final Knicks games")
    ordered_events = sorted(events, key=lambda event: (event[1], event[2]))
    manifest = _manifest(season, boxes, ordered_events, generation, metadata)
    version = manifest["version"]
    manifest_json = _json(manifest)
    manifest_sha256 = hashlib.sha256(manifest_json.encode()).hexdigest()
    async with db.transaction():
        release_id = await db.fetchval(
            """INSERT INTO public.dataset_releases
                 (version,season,source,manifest_sha256,manifest_json,validation_json,
                  validation_passed,status)
               VALUES ($1,$2,$3,$4,$5,'{}',false,'staged')
               ON CONFLICT (version) DO NOTHING RETURNING id""",
            version,
            season,
            RECONCILED_BOX_SOURCE,
            manifest_sha256,
            manifest_json,
        )
        if release_id is None:
            existing = await db.fetchrow(
                "SELECT validation_passed,manifest_json "
                "FROM public.dataset_releases WHERE version=$1",
                version,
            )
            if (
                not existing
                or not existing["validation_passed"]
                or json.loads(existing["manifest_json"]).get("content_sha256")
                != manifest["content_sha256"]
            ):
                raise ValueError(f"Unvalidated or conflicting archive version {version}")
            return version
        game_ids = await _store_games(db, release_id, season, boxes)
        players = await _store_players(db, boxes)
        box_keys = ("release_id", "game_id")
        await db.copy_records_to_table(
            "team_game_stats",
            schema_name="public",
            columns=(*box_keys, "team_id", *STAT_COLUMNS),
            records=(
                (release_id, game_ids[box.game.nba_id], team.team, *team.counts)
                for box in boxes
                for team in box.teams
            ),
        )
        await db.copy_records_to_table(
            "player_game_stats",
            schema_name="public",
            columns=(
                *box_keys,
                "team_id",
                "player_id",
                "starter",
                "position",
                "minutes",
                *STAT_COLUMNS,
            ),
            records=(
                (
                    release_id,
                    game_ids[box.game.nba_id],
                    p.team,
                    players[p.nba_id],
                    p.position is not None,
                    p.position,
                    p.minutes,
                    *p.counts,
                )
                for box in boxes
                for p in box.players
                if p.minutes
            ),
        )
        await stage_events(db, release_id, game_ids, players, ordered_events)
        await db.execute(
            """UPDATE public.dataset_releases SET validation_passed=true, validation_json=$2
               WHERE id=$1""",
            release_id,
            _json({"passed": True, "errors": [], "games": len(boxes)}),
        )
    return version
