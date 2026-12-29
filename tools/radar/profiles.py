"""Exact profile retrieval. Projection distances suggest questions, never claims."""

from __future__ import annotations

import asyncio
import math
from datetime import date
from typing import Any

from basketball_core.radar.features import feature_values, project_scores, standardize
from qdrant_client import QdrantClient, models
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def profile_model(db: AsyncSession, season: str, side: str) -> dict[str, Any] | None:
    row = (
        (
            await db.execute(
                text("""
        SELECT generation,collection,archive_version,model FROM radar.embedding_models
        WHERE season=:season AND side=:side
    """),
                {"season": season, "side": side},
            )
        )
        .mappings()
        .one_or_none()
    )
    return dict(row) if row else None


def _filter(snapshot: dict, **items: str) -> models.Filter:
    return models.Filter(
        must=[
            models.FieldCondition(key=key, match=models.MatchValue(value=value))
            for key, value in {"generation": snapshot["generation"], **items}.items()
        ]
    )


def _scroll(client: QdrantClient, snapshot: dict, **fields: str) -> list[models.Record]:
    page, cursor = client.scroll(
        snapshot["collection"],
        scroll_filter=_filter(snapshot, **fields),
        limit=256,
        with_payload=True,
        with_vectors=["volume_and_style"],
    )
    if cursor is not None:
        raise ValueError("Unexpectedly large profile selection")
    return page


def _effects(
    model: dict,
    old: dict,
    new: dict,
    delta: list[float],
    *,
    old_norm: float = 1.0,
    new_norm: float = 1.0,
) -> list[dict]:
    effects = []
    for j, key in enumerate(model["features"]):
        dz = new[key] / new_norm - old[key] / old_norm
        contribution = dz * math.fsum(
            row[j] * value for row, value in zip(model["components"], delta, strict=True)
        )
        effects.append(
            {"metric": key, "contribution": contribution, "delta_z": new[key] - old[key]}
        )
    return effects


async def drifts(db: AsyncSession, client: QdrantClient, season: str, release: str) -> list[dict]:
    snapshot = await profile_model(db, season, "player")
    if not snapshot or snapshot["archive_version"] != release:
        return []
    points = await asyncio.to_thread(
        _scroll, client, snapshot, season=season, side="player", team_id="NYK"
    )
    profiles = {}
    for item in points:
        payload = item.payload or {}
        if not isinstance(item.vector, dict):
            raise ValueError("Missing profile vector")
        profiles[payload["entity_id"], payload["window"]] = (
            payload,
            item.vector["volume_and_style"],
        )
    ranked = []
    for (entity, window), (current, vector) in profiles.items():
        if window != "rolling_15g" or current["games"] != 15:
            continue
        prior = profiles.get((entity, "season"))
        if prior is None or prior[0]["games"] <= 15:
            continue
        baseline, center = prior
        delta = [a - b for a, b in zip(vector, center, strict=True)]
        effects = _effects(snapshot["model"], baseline["z_features"], current["z_features"], delta)
        drivers = sorted(
            (e for e in effects if e["contribution"] > 0),
            key=lambda e: (-e["contribution"], e["metric"]),
        )[:3]
        if drivers:
            ranked.append(
                {
                    "entity_id": entity,
                    "distance": math.hypot(*delta),
                    "games": baseline["games"],
                    "features": drivers,
                    "generation": snapshot["generation"],
                }
            )
    return sorted(ranked, key=lambda row: (-row["distance"], row["entity_id"]))[:5]


def _neighbors(
    client: QdrantClient,
    snapshot: dict,
    query_z: dict[str, float],
    season: str,
    side: str,
    entity: str,
    style: bool,
    limit: int,
) -> list[dict]:
    model = snapshot["model"]
    vector = project_scores(query_z, model)
    query_norm = math.hypot(*vector) if style else 1.0
    if query_norm < 1e-10:
        return []
    condition = _filter(snapshot, season=season, side=side, window="season")
    condition.must_not = [
        models.FieldCondition(key="entity_id", match=models.MatchValue(value=entity))
    ]
    result = client.query_points(
        snapshot["collection"],
        query=vector,
        using="style_only" if style else "volume_and_style",
        query_filter=condition,
        search_params=models.SearchParams(exact=True),
        with_payload=["entity_id", "team_id", "games", "side", "season", "z_features"],
        limit=limit,
    )
    matches = []
    for point in result.points:
        payload = dict(point.payload or {})
        other_z = payload.pop("z_features")
        other = project_scores(other_z, model)
        other_norm = math.hypot(*other) if style else 1.0
        if other_norm < 1e-10:
            raise ValueError("A zero vector has no style distance")
        # 1 - cosine is half the squared distance between the two unit vectors.
        delta = [
            (b / other_norm - a / query_norm) * (0.5 if style else 1.0)
            for a, b in zip(vector, other, strict=True)
        ]
        effects = _effects(model, query_z, other_z, delta, old_norm=query_norm, new_norm=other_norm)
        expected = 1 - point.score if style else point.score**2
        total = math.fsum(e["contribution"] for e in effects)
        # Qdrant stores float32 vectors.
        if not math.isclose(total, expected, rel_tol=1e-5, abs_tol=2e-6):
            raise ValueError("Profile features do not reconstruct the search distance")
        effects.sort(key=lambda e: (-abs(e["contribution"]), e["metric"]))
        matches.append(
            {
                **payload,
                "score": point.score,
                "distance_kind": "cosine_distance" if style else "squared_euclidean",
                "features": effects[:3],
                "remaining_contribution": math.fsum(e["contribution"] for e in effects[3:]),
            }
        )
    return matches


async def defensive_peers(
    db: AsyncSession, client: QdrantClient, season: str, team: str
) -> list[dict]:
    snapshot = await profile_model(db, season, "defense")
    if not snapshot or team == "NYK":
        return []
    records = await asyncio.to_thread(
        _scroll, client, snapshot, side="defense", season=season, entity_id=team, window="season"
    )
    if len(records) != 1 or not records[0].payload:
        return []
    matches = await asyncio.to_thread(
        _neighbors,
        client,
        snapshot,
        records[0].payload["z_features"],
        season,
        "defense",
        team,
        True,
        7,
    )
    return [item for item in matches if item["entity_id"] != "NYK"][:6]


async def custom_neighbors(
    db: AsyncSession,
    client: QdrantClient,
    season: str,
    side: str,
    entity: str,
    start: str,
    end: str,
    *,
    style: bool,
    reference_season: str | None = None,
) -> list[dict]:
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first > last or side not in {"player", "offense", "defense"}:
        raise ValueError("Invalid profile window or side")
    snapshot = await profile_model(db, season, side)
    if snapshot is None:
        return []
    where = {
        "player": "entity_type='player' AND entity_id=:entity",
        "offense": "entity_type='team' AND team_id=:entity",
        "defense": "entity_type='team' AND opponent_team_id=:entity",
    }[side]
    source = f"""SELECT * FROM radar.game_stats WHERE season=:season AND phase='regular'
        AND game_date BETWEEN :start AND :end AND {where}"""
    if side == "player":
        source = f"""WITH selected AS ({source}) SELECT * FROM selected UNION ALL
            SELECT * FROM radar.game_stats WHERE season=:season AND entity_type='team'
            AND game_id IN (SELECT game_id FROM selected)"""
    else:
        source = f"""WITH selected AS ({source})
            SELECT s.*, other.dreb AS opponent_dreb
            FROM selected s LEFT JOIN radar.game_stats other
              ON other.season=s.season AND other.game_id=s.game_id
             AND other.entity_type='team' AND other.entity_id=s.opponent_team_id
             AND other.opponent_team_id=s.team_id"""
    rows = [
        dict(row)
        for row in (
            await db.execute(
                text(source + " ORDER BY game_date,game_id"),
                {"season": season, "entity": entity, "start": first, "end": last},
            )
        ).mappings()
    ]
    if side != "player" and any(row["opponent_dreb"] is None for row in rows):
        return []
    subject = [row for row in rows if side != "player" or row["entity_type"] == "player"]
    if len(subject) < 5 or sum(r["minutes"] for r in subject) < 100:
        return []
    reference = reference_season or season
    target = snapshot if reference == season else await profile_model(db, reference, side)
    if not target or snapshot["model"]["features"] != target["model"]["features"]:
        return []
    # Different seasons may have different dimensions, signs and component order.
    query_z = standardize(feature_values(rows), snapshot["model"])
    return await asyncio.to_thread(
        _neighbors, client, target, query_z, reference, side, entity, style, 5
    )
