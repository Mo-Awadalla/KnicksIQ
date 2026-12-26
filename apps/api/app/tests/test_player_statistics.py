"""Player aggregate, comparison, leaderboard and presentation contracts."""

from __future__ import annotations

from app.models.box_score import PlayerGameStat
from app.models.game import Game
from app.models.player import Player
from app.tests.support.analytics_workflows import ask, claims, player_archive, query_in_release
from app.tests.support.factual_queries import text
from app.tests.support.player_archive import _seed_release_stats
from sqlalchemy import select, update


async def test_totals_and_averages_use_observed_appearances(client, monkeypatch):
    version, ids = await player_archive(monkeypatch)
    total = await ask(client, "How many points did JB score this season?", version)
    average = await ask(client, "What did JB average per game in points this season?", version)
    total_claim = claims(total)["points:total"]
    average_claim = claims(average)["points:average"]
    assert total_claim["value"] == 50
    assert average_claim["value"] == 25
    assert average_claim["sample_size"] == 2
    expected = sorted(ids[d] for d in ("2026-01-01", "2026-01-03"))
    assert total_claim["game_ids"] == average_claim["game_ids"] == expected
    assert total_claim["release_id"] == average_claim["release_id"] == version


async def test_default_leaderboard_excludes_opponents(db_session):
    release, _ = await _seed_release_stats(db_session)
    game = await db_session.scalar(select(Game).where(Game.release_id == release.id))
    opponent = Player(
        nba_player_id=999001,
        full_name="Kevin Durant",
        team_id="BOS",
        position="F",
        jersey_number="7",
    )
    db_session.add(opponent)
    await db_session.flush()
    db_session.add(
        PlayerGameStat(
            release_id=release.id,
            game_id=game.id,
            player_id=opponent.id,
            team_id="BOS",
            minutes=40,
            points=60,
            field_goals_attempted=25,
        )
    )
    await db_session.commit()

    leaders, _ = await query_in_release("Who led the Knicks in points?", release.version)
    assert claims(leaders)["points:leader"]["value"] == {"name": "Karl-Anthony Towns", "total": 51}


async def test_leader_totals_and_explicit_average_rank_different_players(client, monkeypatch):
    version, _ = await player_archive(monkeypatch)
    total = claims(await ask(client, "Who led the Knicks in points?", version))["points:leader"]
    average = claims(await ask(client, "Who led the Knicks in average points?", version))[
        "points:leader"
    ]
    assert total["value"] == {"name": "Karl-Anthony Towns", "total": 51}
    assert average["value"] == {"name": "Jalen Brunson", "average": 25}
    assert total["release_id"] == average["release_id"] == version


async def test_starts_exclude_zero_minute_rows(db_session):
    release, player = await _seed_release_stats(db_session)
    await db_session.execute(
        update(PlayerGameStat)
        .where(PlayerGameStat.release_id == release.id, PlayerGameStat.player_id == player.id)
        .values(starter=True)
    )
    await db_session.commit()
    result, _ = await query_in_release("How many games did Jalen Brunson start?", release.version)
    starts = claims(result)["starts"]
    assert starts["value"] == starts["sample_size"] == 2


async def test_biggest_win_selects_game_within_opponent_filter(db_session):
    release, _ = await _seed_release_stats(db_session)
    await db_session.execute(
        update(Game)
        .where(Game.release_id == release.id, Game.nba_game_id == "analytics-1")
        .values(home_score=150, away_team_id="TOR")
    )
    await db_session.commit()
    result, _ = await query_in_release(
        "What did Towns do in the biggest win against BOS?", release.version
    )
    assert claims(result)["points:game"]["value"] == 18
    assert claims(result)["game_score"]["value"]["home_score"] == 113


async def test_shooting_percentage_answer_does_not_claim_per_appearance(db_session):
    release, player = await _seed_release_stats(db_session)
    await db_session.execute(
        update(PlayerGameStat)
        .where(PlayerGameStat.player_id == player.id, PlayerGameStat.minutes > 0)
        .values(field_goals_made=4)
    )
    await db_session.commit()
    result, _ = await query_in_release(
        "What was JB's field goal percentage this season?", release.version
    )
    assert claims(result)["field_goal_percentage"]["value"] == 40
    assert "per appearance" not in text(result).lower()
    assert "total" not in text(result).lower()
