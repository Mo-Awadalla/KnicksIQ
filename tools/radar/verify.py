"""Exercise the published Radar on a disposable restored release, without paid inference."""

from __future__ import annotations

import asyncio
import json
import math
import os
from urllib.parse import urlsplit


def _check_attribution(matches: list[dict], *, style: bool) -> None:
    for hit in matches:
        expected = 1 - hit["score"] if style else hit["score"] ** 2
        assert hit["distance_kind"] == ("cosine_distance" if style else "squared_euclidean")
        drivers = hit["features"]
        assert len({entry["metric"] for entry in drivers}) == 3
        effects = [entry["contribution"] for entry in drivers]
        assert effects == sorted(effects, key=abs, reverse=True)
        assert math.isclose(
            math.fsum(effects) + hit["remaining_contribution"],
            expected,
            rel_tol=1e-5,
            abs_tol=2e-6,
        )


async def _verify_defenses(db, client, season: str) -> dict:
    import numpy as np
    from app.services.analyst_profiles import custom_neighbors, profile_model
    from qdrant_client import models
    from sqlalchemy import text

    active = await profile_model(db, season, "defense")
    assert active
    model = active["model"]
    names = model["features"]
    orb = names.index("oreb_pct")
    records, cursor = client.scroll(
        active["collection"],
        limit=30,
        with_payload=True,
        scroll_filter=models.Filter(
            must=[
                models.FieldCondition(key=key, match=models.MatchValue(value=value))
                for key, value in {
                    "side": "defense",
                    "window": "season",
                    "generation": active["generation"],
                }.items()
            ]
        ),
    )
    assert not cursor and len(records) == 30
    scores = {
        point.payload["entity_id"]: np.array([point.payload["z_features"][k] for k in names])
        for point in records
        if point.payload
    }
    counts = (
        await db.execute(
            text("""
        SELECT d.team_id, sum(o.oreb) AS allowed, sum(o.oreb + d.dreb) AS chances
        FROM radar.game_stats d JOIN radar.game_stats o
          ON d.game_id=o.game_id AND d.season=o.season AND d.team_id=o.opponent_team_id
        WHERE d.season=:season AND d.phase='regular' AND d.entity_type='team'
          AND o.entity_type='team'
        GROUP BY d.team_id
    """),
            {"season": season},
        )
    ).all()
    assert len(counts) == len(scores) == 30
    for team, allowed, chances in counts:
        observed = scores[team][orb] * model["scales"][orb] + model["means"][orb]
        assert math.isclose(observed, 100 * allowed / chances, rel_tol=1e-6), team
    axes = np.array(model["components"])
    checked = 0
    for style in (False, True):
        neighbors = {}
        for team in ("ATL", "CLE", "LAL", "NYK"):
            matches = await custom_neighbors(
                db, client, season, "defense", team, "2025-10-01", "2026-04-15", style=style
            )
            assert len(matches) == 5
            _check_attribution(matches, style=style)
            for hit in matches:
                subject = hit["entity_id"]
                q, other = scores[team], scores[subject]
                if style:
                    q = q / np.linalg.norm(axes @ q)
                    other = other / np.linalg.norm(axes @ other)
                gap = other - q
                weights = gap * (axes.T @ axes @ gap) / (2 if style else 1)
                top = sorted(range(len(names)), key=lambda i: (-abs(weights[i]), names[i]))[:3]
                fields = tuple(entry["metric"] for entry in hit["features"])
                assert fields == tuple(names[i] for i in top)
                for entry, i in zip(hit["features"], top, strict=True):
                    assert math.isclose(entry["contribution"], weights[i], abs_tol=2e-6)
                neighbors.setdefault(subject, set()).add(fields)
                checked += 1
        assert any(len(driver_sets) > 1 for driver_sets in neighbors.values())
    return {"verified_defenses": len(counts), "verified_pairs": checked}


async def verify() -> None:
    from app.conversation.facts import FactDesk, lookup_result
    from app.core.config import get_settings
    from app.core.db import AsyncSessionLocal
    from app.main import create_app
    from app.models.dataset_release import DatasetRelease
    from app.services.analyst_matchups import matchup_report
    from app.services.analyst_profiles import (
        custom_neighbors,
        defensive_peers,
        drifts,
        profile_model,
    )
    from app.services.analyst_tools import AnalystTools
    from app.services.qdrant_client import get_qdrant_client
    from sqlalchemy import select, text

    settings = get_settings()
    settings.qdrant_api_key = None
    assert settings.analyst_radar_enabled
    client = get_qdrant_client()
    report = {}
    app = create_app()
    async with app.router.lifespan_context(app), AsyncSessionLocal() as db:
        release = (
            await db.scalars(select(DatasetRelease).where(DatasetRelease.status == "active"))
        ).one()
        season = release.season
        counts = (
            await db.execute(
                text("""
            SELECT season,count(distinct team_id),count(distinct game_id),count(*)
            FROM radar.game_stats GROUP BY season ORDER BY season
        """)
            )
        ).all()
        assert sum(n == 30 and g >= 1230 for _, n, g, _ in counts) >= 3
        assert all(n == 30 for _, n, _, _ in counts)
        report["league"] = [list(row) for row in counts]
        from qdrant_client import models

        report["knicks_per_36"] = {}
        for side in ("offense", "defense"):
            model_row = await profile_model(db, season, side)
            assert model_row
            records, _ = client.scroll(
                model_row["collection"],
                scroll_filter=models.Filter(
                    must=[
                        models.FieldCondition(key=k, match=models.MatchValue(value=v))
                        for k, v in {
                            "generation": model_row["generation"],
                            "side": side,
                            "entity_id": "NYK",
                            "window": "season",
                        }.items()
                    ]
                ),
                limit=2,
            )
            assert len(records) == 1 and records[0].payload
            model = model_row["model"]
            index = model["features"].index("points_per_36")
            z = records[0].payload["z_features"]["points_per_36"]
            rate = z * model["scales"][index] + model["means"][index]
            expected = await db.scalar(
                text("""
                SELECT 36.0 * sum(points) / (sum(minutes) / 5.0)
                FROM radar.game_stats WHERE season=:season AND phase='regular'
                  AND entity_type='team'
                  AND CASE WHEN :side='offense' THEN team_id ELSE opponent_team_id END='NYK'
            """),
                {"season": season, "side": side},
            )
            assert expected is not None and math.isclose(rate, expected, rel_tol=1e-6)
            report["knicks_per_36"][side] = rate
        for table in ("knicks_pbp", "knicks_matchups"):
            total, other = (
                await db.execute(
                    text(f"""
                SELECT count(*),count(*) FILTER (WHERE NOT EXISTS (
                    SELECT 1 FROM radar.game_stats g WHERE g.season=k.season
                    AND g.game_id=k.game_id AND g.team_id='NYK' AND g.entity_type='team'
                )) FROM radar.{table} k
            """)
                )
            ).one()
            assert total and not other
            report[table] = total
        changes = await drifts(db, client, season, release.version)
        assert 3 <= len(changes) <= 5 and all(c["features"] for c in changes)
        assert changes == await drifts(db, client, season, release.version)
        assert not await drifts(db, client, season, "wrong-release")
        report["changes"] = changes
        peers = [p["entity_id"] for p in await defensive_peers(db, client, season, "BOS")]
        assert len(set(peers)) == 6 and "BOS" not in peers
        report["defensive_peers"] = peers
        matchup = await matchup_report(
            db, client, season, "1628973", "BOS", release=release.version
        )
        assert matchup["peers"] == peers and matchup["surprises"]
        assert all(r["games"] == 4 and r["low_sample"] for r in matchup["direct"])
        assert all(r["games"] > 4 for r in matchup["pooled"])
        for row in matchup["pooled"]:
            expected = row["observed"] - (row["baseline"] + row["defense"] - row["league"])
            assert abs(row["residual"] - expected) < 1e-8
        report["matchup"] = matchup
        _check_attribution(matchup["peer_profiles"], style=True)
        report["rebound_checks"] = await _verify_defenses(db, client, season)
        historical = await custom_neighbors(
            db,
            client,
            season,
            "player",
            "1628973",
            "2025-11-10",
            "2025-12-20",
            style=True,
            reference_season="2024-25",
        )
        assert historical and all(n["season"] == "2024-25" for n in historical)
        _check_attribution(historical, style=True)
        report["historical"] = historical
        for style in (True, False):
            neighbors = await custom_neighbors(
                db, client, season, "player", "1628973", "2025-11-10", "2025-12-20", style=style
            )
            assert neighbors and all(n["entity_id"] != "1628973" for n in neighbors)
            assert neighbors == await custom_neighbors(
                db, client, season, "player", "1628973", "2025-11-10", "2025-12-20", style=style
            )
            _check_attribution(neighbors, style=style)
            report["style" if style else "volume"] = neighbors
        assert not await custom_neighbors(
            db, client, season, "player", "1628973", "2025-11-10", "2025-11-11", style=True
        )
        question = "Give me something interesting about the Knicks."
        tools = AnalystTools(db, release, question, season, {})
        await tools.prepare()
        result = await lookup_result(tools, request_id="drift")
        assert result.status == "ok" and result.candidates
        assert result.candidates[0].fact_family == "profile_drift"
        assert all(c.metric_id.startswith("cohort:") for c in result.claims)
        for claim in result.claims:
            assert isinstance(claim.value, dict)
            assert (
                claim.value["sample_size_games"] == 15 and claim.value["baseline_sample_size"] > 15
            )
            assert not claim.value["low_sample_warning"]
        settings.analyst_radar_enabled = False
        catalog = AnalystTools(db, release, question, season, {})
        await catalog.prepare()
        old = await lookup_result(catalog, request_id="catalog")
        assert old.candidates and all(c.fact_family != "profile_drift" for c in old.candidates)
        settings.analyst_radar_enabled = True
        desk = FactDesk(season, {}, 6000, "diagnostic")
        try:
            report["discovery"] = await desk.lookup(question)
            facts = report["discovery"]["facts"]
            assert facts and all("15" in f["text"] and "regular-season" in f["text"] for f in facts)
            found = await desk.lookup("How does Brunson handle Boston's defense?")
            texts = [f["text"] for f in found["facts"]]
            assert "BOS alone" in texts[0] and "4 appearances" in texts[0]
            assert "plus six" in texts[1] and str(matchup["pooled"][0]["games"]) in texts[1]
            report["matchup_answer"] = texts
            exact = await desk.lookup(
                "How many points did Jalen Brunson score on October 26, 2025?"
            )
            assert "37 points" in exact["facts"][0]["text"]
        finally:
            await desk.close()
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    for key in ("DB_URL", "REDIS_URL", "QDRANT_URL"):
        if urlsplit(os.environ[key]).hostname != "127.0.0.1":
            raise SystemExit("Verification requires disposable loopback services")
    os.environ.update(
        ANALYST_RADAR_ENABLED="true",
        QDRANT_API_KEY="",
        AI_PROVIDER="none",
        RAG_QDRANT_CLOUD_INFERENCE="false",
        RAG_QDRANT_ENABLED="false",
    )
    asyncio.run(verify())
