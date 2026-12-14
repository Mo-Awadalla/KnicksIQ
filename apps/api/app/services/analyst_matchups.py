"""Rank matchup hypotheses in percentage points, keeping opponents and peer pools distinct."""

from __future__ import annotations

from typing import Any

from app.services.analyst_profiles import defensive_peers, profile_model
from qdrant_client import QdrantClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_MATCHUPS = text("""
WITH season AS (
    SELECT * FROM radar.game_stats WHERE season=:season AND phase='regular'
      AND (entity_type='team' OR (team_id='NYK' AND entity_id=:entity))
), groups AS (
    SELECT label, team_id, game_id, game_date, minutes, fga, fgm, fg3a, fg3m, fta, tov
    FROM season s CROSS JOIN LATERAL (VALUES
      ('observed', s.entity_id=:entity AND s.opponent_team_id=ANY(:opponents)),
      ('baseline', s.entity_id=:entity),
      ('defense', s.entity_type='team' AND s.team_id<>'NYK' AND s.opponent_team_id=ANY(:opponents)),
      ('league', s.entity_type='team' AND s.team_id<>'NYK')
    ) AS selected(label,include_row) WHERE include_row
), totals AS (
    SELECT label, count(*) AS games, min(game_date) AS first_day, max(game_date) AS last_day,
           sum(minutes) AS minutes,sum(fga) AS fga,sum(fgm) AS fgm,sum(fg3a) AS fg3a,
           sum(fg3m) AS fg3m,sum(fta) AS fta,sum(tov) AS tov
    FROM groups GROUP BY label
), rates AS (
    SELECT label, games, minutes, first_day, last_day, metric, denominator,
           (100.0 * numerator / nullif(denominator,0))::float8 AS value
    FROM totals CROSS JOIN LATERAL (VALUES
        ('3pa_rate', fg3a, fga), ('fg_pct', fgm, fga),
        ('efg_pct', fgm + 0.5*fg3m, fga), ('ft_rate', fta, fga),
        ('tov_pct', tov, fga + 0.44*fta + tov)
    ) AS stats(metric,numerator,denominator)
)
SELECT o.metric, o.games, o.minutes, o.first_day, o.last_day, o.denominator::float8,
       o.value AS observed, b.value AS baseline, d.value AS defense, l.value AS league,
       b.games AS baseline_games,d.games AS defense_team_games,l.games AS league_team_games,
       o.value - (b.value + d.value - l.value) AS residual,
       (o.games<5 OR o.minutes<100 OR o.denominator<25 OR d.games<5) AS low_sample
FROM rates o JOIN rates b USING(metric) JOIN rates d USING(metric) JOIN rates l USING(metric)
WHERE o.label='observed' AND b.label='baseline' AND d.label='defense' AND l.label='league'
AND o.value IS NOT NULL AND b.value IS NOT NULL AND d.value IS NOT NULL AND l.value IS NOT NULL
ORDER BY abs(o.value - (b.value + d.value - l.value)) DESC, o.metric
""")


async def matchup_report(
    db: AsyncSession,
    client: QdrantClient,
    season: str,
    entity: str,
    opponent: str,
    *,
    release: str | None = None,
) -> dict[str, Any]:
    """Entity is NYK or an NBA player ID. League rates are estimates, not a causal model."""
    if entity != "NYK" and not entity.isdecimal():
        raise ValueError("A matchup requires NYK or an NBA player ID")
    model = await profile_model(db, season, "defense")
    if not model or (release is not None and model["archive_version"] != release):
        return {}
    profiles = await defensive_peers(db, client, season, opponent)
    if len(profiles) < 5:
        return {}
    peers = [p["entity_id"] for p in profiles]
    report = {
        "season": season,
        "entity_id": entity,
        "generation": model["generation"],
        "opponent": opponent,
        "peers": peers,
        "peer_profiles": profiles,
    }
    for label, teams in (("direct", [opponent]), ("pooled", [opponent, *peers])):
        records = (
            (
                await db.execute(
                    _MATCHUPS,
                    {
                        "season": season,
                        "entity": entity,
                        "opponents": teams,
                    },
                )
            )
            .mappings()
            .all()
        )
        report[label] = [
            dict(r, first_day=str(r["first_day"]), last_day=str(r["last_day"])) for r in records
        ]
    latest = await profile_model(db, season, "defense")
    if not latest or latest["generation"] != model["generation"]:
        return {}
    report["surprises"] = [r["metric"] for r in report["pooled"] if not r["low_sample"]][:3]
    return report
