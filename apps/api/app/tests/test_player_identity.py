"""Player aliases and opponent filters through the active factual lookup."""

from __future__ import annotations

from app.models.box_score import PlayerGameStat
from app.models.game import Game
from app.models.player import Player
from app.tests.support.analytics_workflows import claims, query_in_release
from app.tests.support.player_archive import _seed_release_stats
from sqlalchemy import select


async def test_player_alias_and_opponent_carry_into_the_next_stat(db_session):
    release, _ = await _seed_release_stats(db_session)
    games = list(
        (
            await db_session.execute(
                select(Game).where(Game.release_id == release.id).order_by(Game.id)
            )
        ).scalars()
    )
    games[0].away_team_id = "TOR"
    games[1].away_team_id = "TOR"
    await db_session.commit()
    points, state = await query_in_release(
        "What did KAT average in points vs the Raps?", release.version
    )
    rebounds, _ = await query_in_release(
        "What about his rebounds per game?", release.version, state
    )
    scoring = claims(points)["points:average"]
    rebounding = claims(rebounds)["rebounds:average"]
    assert scoring["value"] == 16.5
    assert rebounding["value"] == 10
    assert scoring["subject_id"] == rebounding["subject_id"]
    assert scoring["game_ids"] == rebounding["game_ids"] == [games[0].id, games[1].id]


async def test_mikal_typo_summary_reaches_public_player_route(db_session):

    release, _ = await _seed_release_stats(db_session)
    player = (
        await db_session.execute(select(Player).where(Player.full_name == "Mikal Bridges"))
    ).scalar_one()
    game = (
        await db_session.execute(
            select(Game).where(Game.release_id == release.id).order_by(Game.id).limit(1)
        )
    ).scalar_one()
    game.away_team_id = "TOR"
    db_session.add(
        PlayerGameStat(
            release_id=release.id,
            game_id=game.id,
            player_id=player.id,
            team_id="NYK",
            minutes=30,
            points=17,
            rebounds=4,
            assists=3,
        )
    )
    await db_session.commit()
    from app.services.analyst_tools import AnalystTools
    from app.tests.support.factual_queries import lookup, text

    tools = AnalystTools(db_session, release, "Did Mikal play well aginst Toronto?", "2025-26", {})
    await tools.prepare()
    result = await lookup(tools)
    assert result.status == "ok"
    values = {claim.metric_id: claim.value for claim in result.claims}
    assert values["points:game"] == 17
    assert values["rebounds:game"] == 4
    assert values["assists:game"] == 3
    assert "Mikal Bridges" in text(result)
    assert tools.scope is not None
    assert tools.scope.opponent_id == "TOR"
    assert all(claim.game_ids == [game.id] for claim in result.claims)
    assert set(values) == {"points:game", "rebounds:game", "assists:game", "game_score"}
    assert all(
        claim.subject_id == f"player:{player.id}"
        for claim in result.claims
        if claim.metric_id != "game_score"
    )
