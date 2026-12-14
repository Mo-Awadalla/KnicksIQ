"""Stage a complete, independently addressable profile generation before SQL publication."""

from __future__ import annotations

import math
import uuid
from typing import Any

from qdrant_client import QdrantClient, models

_BATCH = 128
_DISTANCES = {"volume_and_style": models.Distance.EUCLID, "style_only": models.Distance.COSINE}


def _point(row: dict[str, Any], generation: str) -> models.PointStruct:
    key = ":".join(row[key] for key in ("season", "side", "entity_id", "window"))
    vector = row["vector"]
    if not all(math.isfinite(n) for n in vector) or math.hypot(*vector) < 1e-10:
        raise ValueError(f"Undefined style for {key}")
    payload = {
        key: row[key]
        for key in (
            "season",
            "side",
            "entity_type",
            "entity_id",
            "team_id",
            "window",
            "minutes",
            "games",
        )
    }
    z = row["z_features"]
    payload.update(
        generation=generation,
        z_features=z,
        top_z_features={k: z[k] for k in sorted(z, key=lambda k: -abs(z[k]))[:3]},
    )
    return models.PointStruct(
        id=str(uuid.uuid5(uuid.NAMESPACE_URL, "knicksiq:radar:" + key)),
        vector={name: vector for name in _DISTANCES},
        payload=payload,
    )


def complete_index(client: QdrantClient, collection: str, generation: str, expected: int) -> bool:
    if not client.collection_exists(collection):
        return False
    match = models.Filter(
        must=[models.FieldCondition(key="generation", match=models.MatchValue(value=generation))]
    )
    return client.count(collection, count_filter=match, exact=True).count == expected


def stage_index(
    client: QdrantClient,
    collection: str,
    generation: str,
    profiles: list[dict[str, Any]],
    size: int,
) -> None:
    points = [_point(row, generation) for row in profiles]
    if not points or len({p.id for p in points}) != len(points):
        raise ValueError("Missing or duplicate profile identity")
    if not client.collection_exists(collection):
        client.create_collection(
            collection_name=collection,
            vectors_config={
                name: models.VectorParams(size=size, distance=distance)
                for name, distance in _DISTANCES.items()
            },
            hnsw_config=models.HnswConfigDiff(m=0),
            on_disk_payload=True,
        )
    info = client.get_collection(collection)
    vectors = info.config.params.vectors
    if (
        not isinstance(vectors, dict)
        or set(vectors) != set(_DISTANCES)
        or any(
            vectors[name].size != size or vectors[name].distance != distance
            for name, distance in _DISTANCES.items()
        )
    ):
        raise ValueError("Incompatible profile collection")
    # Qdrant Cloud rejects a filtered read on a field without a payload index.
    fields = info.payload_schema
    for field in ("generation", "season", "side", "team_id", "entity_id", "window", "entity_type"):
        if field not in fields:
            client.create_payload_index(
                collection,
                field_name=field,
                field_schema=models.PayloadSchemaType.KEYWORD,
                wait=True,
            )
    for start in range(0, len(points), _BATCH):
        client.upsert(collection, points[start : start + _BATCH], wait=True)
    if not complete_index(client, collection, generation, len(points)):
        raise ValueError("Profile publication is incomplete")
    match = models.Filter(
        must=[models.FieldCondition(key="generation", match=models.MatchValue(value=generation))]
    )
    for name in _DISTANCES:
        result = client.query_points(
            collection,
            query=profiles[0]["vector"],
            using=name,
            query_filter=match,
            search_params=models.SearchParams(exact=True),
            limit=1,
        )
        target = 1.0 if name == "style_only" else 0.0
        if not result.points or not math.isclose(result.points[0].score, target, abs_tol=1e-4):
            raise ValueError(f"Failed {name} exact search check")
