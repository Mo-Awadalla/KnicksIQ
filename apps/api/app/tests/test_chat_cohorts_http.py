"""Player conditions select games; the requested measure still decides what to count."""

from datetime import date

import httpx
import pytest
from app.models.box_score import PlayerGameStat
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.tests.support.chat_client import runtime, token
from app.tests.test_chat_fan_journeys import exchange
from app.tests.test_chat_measure_set_http import seed_measure_sets
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

__all__ = ["runtime"]


@pytest.fixture
async def client(runtime):
    # Regular season, chronologically: 20 W (start), DNP W, 30 L (bench),
    # 20 L (bench), 10 W (start), missing box score L. A playoff win is separate.
    await seed_measure_sets(runtime.url)
    engine = create_async_engine(runtime.url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            first = (
                await db.scalars(select(PlayerGameStat).where(PlayerGameStat.points == 20))
            ).one()
            first.starter = True
            for day, score, points in ((4, 95, 20), (5, 105, 10), (6, 98, None)):
                game = Game(
                    release_id=first.release_id,
                    nba_game_id=f"cohort-{day}",
                    season="2025-26",
                    game_date=date(2026, 1, day),
                    home_team_id="NYK",
                    away_team_id="BOS",
                    home_score=score,
                    away_score=100,
                    status="final",
                    season_type="regular",
                    source_name="test",
                )
                db.add(game)
                if points is not None:
                    await db.flush()
                    db.add(
                        PlayerGameStat(
                            release_id=first.release_id,
                            game_id=game.id,
                            player_id=first.player_id,
                            team_id="NYK",
                            minutes=32,
                            starter=day == 5,
                            points=points,
                        )
                    )
    finally:
        await engine.dispose()
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as chat:
        yield chat


async def test_appearance_status_is_not_inferred_from_missing_box_scores(client):
    headers = token()
    with_player, rev = await exchange(
        client, headers, "What was our record with Brunson this season?", 0
    )
    assert "2 wins and 2 losses" in with_player and "4 games" in with_player, with_player
    switched, _ = await exchange(client, headers, "And without him?", rev)
    assert "1 win and 0 losses" in switched and "1 game" in switched, switched
    without, _ = await exchange(client, token(), "What's the Knicks' record without Brunson?", 0)
    assert "1 win and 0 losses" in without and "1 game" in without, without
    assert "missing" in without.lower(), without
    points, _ = await exchange(
        client, token(), "How many points per game did the Knicks score in games Brunson missed?", 0
    )
    assert "112.0 points per game" in points and "1 game" in points, points
    in_window, _ = await exchange(
        client,
        token(),
        "In the Knicks' last 3 games, how many points per game did the Knicks score "
        "when Brunson played?",
        0,
    )
    assert "100.0 points per game" in in_window and "2 games" in in_window, in_window
    absent, _ = await exchange(
        client, token(), "What was our record without Brunson in the playoffs?", 0
    )
    assert "no observed games" in absent.lower(), absent
    split, _ = await exchange(
        client, token(), "Compare the Knicks' record with and without Brunson this season.", 0
    )
    assert "2 wins and 2 losses" in split and "1 win and 0 losses" in split, split


async def test_only_reconciled_appearance_boxes_can_establish_an_absence(client, runtime):
    engine = create_async_engine(runtime.url)
    try:
        async with engine.begin() as db:
            # The nightly source reconciles every minute, then stores only appearances.
            # The unrelated game with no player box for either team stays unknown.
            source = "kaggle-nba-box-scores"
            await db.execute(update(DatasetRelease).values(source=source))
            await db.execute(
                update(Game).where(Game.nba_game_id == "analytics-2").values(source_name=source)
            )
            await db.execute(delete(PlayerGameStat).where(PlayerGameStat.minutes == 0))
    finally:
        await engine.dispose()
    reply, _ = await exchange(client, token(), "What was our record without Brunson?", 0)
    assert "1 win and 0 losses" in reply and "missing" in reply, reply
    share, _ = await exchange(
        client, token(), "What share of team points did Brunson have against Boston this season?", 0
    )
    assert "can't verify" in share.lower(), share
    narrowed, _ = await exchange(
        client, token(), "What was our record without Brunson on January 2, 2026?", 0
    )
    assert "1 win and 0 losses" in narrowed and "missing" not in narrowed, narrowed


async def test_previous_window_inherits_the_unit_not_the_dates(client):
    reply, _ = await exchange(
        client,
        token(),
        "Compare Brunson's points per game in his most recent two games to the previous two.",
        0,
    )
    assert "15.0 points per game" in reply and "25.0 points per game" in reply, reply
    assert "10.0 points per game lower" in reply, reply


async def test_the_rate_after_a_role_split_cannot_change_the_games(client):
    headers = token()
    _, rev = await exchange(client, headers, "What was Brunson's PPG off the bench?", 0)
    rate, _ = await exchange(client, headers, "And what was that per 36 minutes?", rev)
    assert "26.5 points per 36" in rate and "2 appearances" in rate and "bench" in rate, rate


async def test_missed_and_played_each_keep_their_record(client):
    headers = token()
    _, rev = await exchange(client, headers, "How many points did Brunson score this season?", 0)
    split, _ = await exchange(
        client, headers, "What's the record in games he missed versus games he played?", rev
    )
    assert "without Jalen Brunson" in split and "1 win and 0 losses" in split, split
    assert "with Jalen Brunson" in split and "2 wins and 2 losses" in split, split


async def test_each_role_means_starter_and_reserve_not_a_full_season(client):
    headers = token()
    _, rev = await exchange(client, headers, "What was Brunson's PPG this season?", 0)
    split, _ = await exchange(
        client, headers, "Can you back that up with his scoring in each role?", rev
    )
    assert "starter" in split and "15.0 points per game" in split, split
    assert "bench" in split and "25.0 points per game" in split, split
    assert "2 appearances" in split and "4 appearances" not in split, split


async def test_roles_narrow_the_previous_measure_not_the_entire_roster(client):
    headers = token()
    _, rev = await exchange(client, headers, "What are Brunson's points per game this season?", 0)
    starts, rev = await exchange(client, headers, "And only in his starts?", rev)
    assert "15.0 points per game" in starts and "2 appearances" in starts, starts
    bench, _ = await exchange(client, headers, "How about off the bench?", rev)
    assert "25.0 points per game" in bench and "2 appearances" in bench, bench
    total, _ = await exchange(
        client, token(), "How many total points did Brunson score off the bench against Boston?", 0
    )
    assert "20 total points" in total and "1 appearance" in total, total
    split, _ = await exchange(
        client,
        token(),
        "Compare Brunson's total points as a starter vs off the bench this season.",
        0,
    )
    assert "30 total points" in split and "50 total points" in split, split
    team, _ = await exchange(
        client,
        token(),
        "How many points per game did the Knicks score with Brunson off the bench?",
        0,
    )
    assert "92.5 points per game" in team and "2 games" in team, team


async def test_threshold_is_a_player_predicate_not_the_requested_team_measure(client):
    headers = token()
    count, rev = await exchange(
        client, headers, "How many times did Brunson score exactly 20 points this season?", 0
    )
    assert "2 of 4" in count and "exactly 20 points" in count, count
    result, _ = await exchange(client, headers, "How many of those games did we win?", rev)
    assert "1 win" in result and "2 games" in result and "total points" not in result, result
    for predicate, expected in (
        ("exactly 20 points", "1 win and 1 loss"),
        ("exactly 10 points", "1 win and 0 losses"),
        ("more than 20 points", "0 wins and 1 loss"),
        ("at least 20 points", "1 win and 2 losses"),
        ("fewer than 20 points", "1 win and 0 losses"),
        ("at most 20 points", "2 wins and 1 loss"),
        ("at least 20 points as a starter", "1 win and 0 losses"),
        ("at least 20 points on the road", "0 wins and 1 loss"),
        ("20+ points", "1 win and 2 losses"),
        ("20 points or more", "1 win and 2 losses"),
        ("20 or fewer points", "2 wins and 1 loss"),
        ("= 20 points", "1 win and 1 loss"),
        ("exactly 20", "1 win and 1 loss"),
        ("at least 20 points and more than 3 assists", "0 wins and 1 loss"),
    ):
        question = f"What is the Knicks' record this season when Brunson scores {predicate}?"
        answer, _ = await exchange(client, token(), question, 0)
        assert expected in answer and "total points" not in answer, (question, answer)
    points, _ = await exchange(
        client,
        token(),
        "What did the Knicks average in points when Brunson scored exactly 20 points?",
        0,
    )
    assert "103.0 points per game" in points and "2 games" in points, points
    combined, _ = await exchange(
        client,
        token(),
        "What were the Knicks' record and points per game when Brunson scored exactly 20 points?",
        0,
    )
    assert "1 win and 1 loss" in combined and "103.0 points per game" in combined, combined
    headers = token()
    _, rev = await exchange(
        client, headers, "What is our record when Brunson scores at least 20 points?", 0
    )
    road, _ = await exchange(client, headers, "How about on the road?", rev)
    assert "0 wins and 1 loss" in road and "at least 20 points" in road, road
    recent, _ = await exchange(
        client,
        token(),
        "Over Brunson's last 2 appearances, what was our record in games he started?",
        0,
    )
    assert "1 win and 0 losses" in recent and "1 game" in recent, recent
    for scoring in ("20+ points", "20 points or more", ">= 20 points"):
        count, _ = await exchange(
            client, token(), f"How many times did Brunson score {scoring} this season?", 0
        )
        assert "3 of 4" in count and "at least 20 points" in count, count


async def test_a_hypothetical_new_cutoff_is_a_recalculation_not_a_forecast(client):
    headers = token()
    exact, rev = await exchange(
        client, headers, "What's our record when Brunson scores exactly 20 points?", 0
    )
    assert "1 win and 1 loss" in exact, exact
    above, _ = await exchange(client, headers, "What if he scores more than 20?", rev)
    assert "0 wins and 1 loss" in above and "more than 20 points" in above, above


async def test_relative_windows_skip_the_right_unit_without_backfilling(client):
    compare, _ = await exchange(
        client,
        token(),
        "Compare Brunson's points per game in his last 2 appearances with the two appearances "
        "immediately before those.",
        0,
    )
    assert "15.0 points per game" in compare and "25.0 points per game" in compare, compare
    before, _ = await exchange(
        client,
        token(),
        "What was the Knicks' record in the two games immediately before their last two games?",
        0,
    )
    assert "0 wins and 2 losses" in before and "2 games" in before, before
    excluded, _ = await exchange(
        client,
        token(),
        "How many total points did Brunson score in his last 3 games "
        "excluding the most recent one?",
        0,
    )
    assert "50 total points" in excluded and "2 appearances" in excluded, excluded
    bench, _ = await exchange(
        client,
        token(),
        "In Brunson's last four appearances excluding the latest one, how many total points "
        "did he score off the bench?",
        0,
    )
    assert "50 total points" in bench and "2 appearances" in bench, bench
    headers = token()
    _, rev = await exchange(
        client, headers, "What did Brunson average in points in his last two appearances?", 0
    )
    earlier, rev = await exchange(client, headers, "And the two appearances before those?", rev)
    assert "25.0 points per game" in earlier and "2 appearances" in earlier, earlier
    assists, _ = await exchange(client, headers, "How many total assists in those games?", rev)
    assert "10 total assists" in assists and "2 appearances" in assists, assists
    team_window, _ = await exchange(
        client,
        token(),
        "In the Knicks' last 5 games, how many points per game did Brunson average "
        "in the games he played?",
        0,
    )
    assert "20.0 points per game" in team_window and "3 appearances" in team_window, team_window
    for position, expected in (("first", "2 wins and 0 losses"), ("last", "1 win and 1 loss")):
        control, _ = await exchange(
            client, token(), f"What was the Knicks' record in their {position} 2 games?", 0
        )
        assert expected in control, control


async def test_unsupported_conditions_never_become_a_whole_season_record(client):
    for condition in (
        "with Brunson on the court",
        "when Brunson scores between 16 and 28 points",
        "when Brunson scores at least 20 points or grabs exactly 5 rebounds",
        "when Brunson scored at least 20 points and had 3 rebounds",
        "when Brunson missed at least 3 shots",
        "when Brunson missed shots",
        "with Brunson on the bench",
        "without Brunson and Towns",
    ):
        result, _ = await exchange(client, token(), f"What was the Knicks' record {condition}?", 0)
        assert "wins" not in result and "losses" not in result, result
        assert "?" in result or "can't" in result.lower(), result
    for question in (
        "How many times did Brunson score between 10 and 20 points?",
        "How many points per game did the Knicks score when Brunson missed free throws?",
    ):
        result, _ = await exchange(client, token(), question, 0)
        assert "?" in result or "can't" in result.lower(), result
        assert "total points" not in result and "points per game" not in result, result
