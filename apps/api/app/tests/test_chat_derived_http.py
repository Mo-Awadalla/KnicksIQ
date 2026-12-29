"""Derived answers through streaming, readback and replay, with unequal populations."""

from datetime import date
from pathlib import Path

import httpx
import pytest
from app.models.box_score import PlayerGameStat
from app.models.game import Game
from app.tests.support.chat_client import runtime, state, token
from app.tests.test_chat_fan_journeys import exchange
from app.tests.test_chat_measure_set_http import seed_measure_sets
from sqlalchemy import update
from sqlalchemy.ext.asyncio import create_async_engine

__all__ = ["runtime"]


async def _direct(runtime, *conversations):
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        for conversation in conversations:
            headers, rev = token(), 0
            for question, expected in conversation:
                reply, rev = await exchange(client, headers, question, rev)
                for fragment in expected:
                    assert fragment.lower() in reply.lower(), (question, fragment, reply)
    assert not (await state(runtime))["requests"]


async def test_minutes_and_ratios_pool_each_players_appearances_before_dividing(runtime):
    await seed_measure_sets(runtime.url)
    engine = create_async_engine(runtime.url)
    try:
        async with engine.begin() as db:
            await db.execute(
                update(PlayerGameStat).where(PlayerGameStat.points == 30).values(turnovers=3)
            )
    finally:
        await engine.dispose()
    await _direct(
        runtime,
        [
            (
                "How many points per 36 minutes is Brunson averaging this season?",
                ("Brunson", "25.7 points per 36", "regular season"),
            ),
        ],
        [
            (
                "Compare points per-36 for Brunson and Towns in the regular season.",
                ("Brunson", "25.7 points per 36", "Towns", "19.1 points per 36"),
            ),
            ("And rebounds per 36 for Towns?", ("Towns", "11.3 rebounds per 36")),
        ],
        [
            (
                "What was Brunson's assist to turnover ratio this season?",
                ("Brunson", "2.5", "assists per turnover"),
            ),
            ("And his AST/TO in the playoffs?", ("Brunson", "2.25", "playoff")),
            ("And the regular season?", ("Brunson", "2.5", "regular season")),
            ("And the Knicks?", ("Knicks", "1.89 assists per turnover", "regular season")),
        ],
        [
            (
                "What was Brunson's AST/TO against Boston this season?",
                ("Brunson", "2.0", "assists per turnover", "BOS"),
            ),
            (
                "How many points per 36 minutes for Brunson against Boston this season?",
                ("Brunson", "21.2 points per 36", "BOS"),
            ),
        ],
        [
            (
                "What was the Knicks' assist-to-turnover ratio in regular season wins?",
                ("Knicks", "2.0", "assists per turnover", "wins"),
            ),
        ],
        [
            (
                "How many total assists, turnovers and points did Brunson have this season?",
                ("10 total assists", "4 total turnovers", "50 total points"),
            ),
        ],
        [
            (
                "What was Towns' steal-to-turnover ratio this season?",
                ("0.00 steals per turnover",),
            ),
        ],
    )


async def test_team_shares_include_games_missed_and_rates_pool_team_attempts(runtime):
    await seed_measure_sets(runtime.url)
    await _direct(
        runtime,
        [
            (
                "What percentage of all Knicks points this season were scored by Brunson?",
                ("Brunson", "16.0%", "50 of 313", "points"),
            ),
        ],
        [
            (
                "What share of team assists did Brunson have against Boston this season?",
                ("Brunson", "3.8%", "2 of 52", "assists", "BOS"),
            ),
        ],
        [
            (
                "Was Towns above or below the Knicks' free throw percentage at home this "
                "regular season, and by how many percentage points?",
                ("Towns", "100.0%", "13.6 percentage points above", "Knicks", "86.4%", "home"),
            ),
        ],
        [
            (
                "What share of team points did Towns and Brunson combine for this season?",
                ("Towns", "Brunson", "32.3%", "101 of 313"),
            ),
        ],
        [
            ("What was Towns' free throw percentage at home?", ("100.0%", "home")),
            (
                "How does that compare to the team average?",
                ("Towns", "100.0%", "13.6 percentage points above", "Knicks", "86.4%", "home"),
            ),
        ],
    )


async def test_undefined_ratio_and_unavailable_benchmarks_are_not_other_stats(runtime):
    await _direct(
        runtime,
        [
            (
                "What is Brunson's AST/TO ratio this season?",
                ("Brunson", "undefined", "turnovers"),
            ),
        ],
        [
            (
                "Is Towns' three point percentage above league average this season?",
                ("Towns", "25.0%", "league", "can't"),
            ),
        ],
        [
            (
                "What share of the Knicks' assists did Towns have this season?",
                ("Knicks", "assists", "can't"),
            ),
        ],
        [
            (
                "How many points did Brunson score per 100 possessions this season?",
                ("can't", "possessions"),
            ),
        ],
    )


async def _seed_league(runtime, *, close_rates=False):
    if not runtime.url.startswith("postgresql"):
        pytest.skip("Published league projections require PostgreSQL")
    await seed_measure_sets(runtime.url)
    engine = create_async_engine(runtime.url)
    try:
        async with engine.begin() as db:
            schema = Path(__file__).resolve().parents[4] / "tools/radar/schema.sql"
            for statement in schema.read_text().split(";"):
                if statement.strip():
                    await db.exec_driver_sql(statement)
            await db.exec_driver_sql(
                "INSERT INTO radar.embedding_models VALUES "
                "('2025-26', 'player', 'v1', 'fixture', 'analytics-test', '{}', '{}')"
            )
            await db.exec_driver_sql(
                "INSERT INTO radar.game_stats VALUES "
                "('2025-26','1','2026-01-01','regular','team','BOS','BOS','NYK',240,"
                "100,90,40,30,10,15,10,10,20,25,10,5,3,15),"
                "('2025-26','1','2026-01-01','regular','team','NYK','NYK','BOS',240,"
                "111,90,45,20,5,20,16,10,20,22,14,3,4,16)"
            )
            if close_rates:
                await db.execute(
                    update(PlayerGameStat)
                    .where(PlayerGameStat.field_goals_attempted == 12)
                    .values(three_pointers_made=3, three_pointers_attempted=9)
                )
                await db.execute(
                    update(PlayerGameStat)
                    .where(PlayerGameStat.field_goals_attempted == 6)
                    .values(three_pointers_made=2, three_pointers_attempted=5)
                )
                await db.exec_driver_sql(
                    "UPDATE radar.game_stats SET "
                    "points=CASE WHEN team_id='NYK' THEN 111 ELSE 101 END, "
                    "fg3a=CASE WHEN team_id='NYK' THEN 71 ELSE 70 END, "
                    "fg3m=CASE WHEN team_id='NYK' THEN 25 ELSE 24 END"
                )
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        # 51 / 63.52 vs 212 / 390.8: 26.04198 points, not 80.28967 - 54.2.
        (
            "Was Towns' true shooting percentage above league average this season?",
            ("Yes", "80.3%", "26.0 percentage points above", "54.2%"),
        ),
        # 8 / 23 vs 49 / 141: both display as 34.8%, but rounding the league flips the verdict.
        (
            "Was Towns' three point percentage above league average this season?",
            ("Yes", "34.8%", "less than 0.1 percentage points above", "league"),
        ),
    ],
)
async def test_league_gap_uses_unrounded_rates(runtime, question, expected):
    await _seed_league(runtime, close_rates=True)
    await _direct(runtime, [(question, expected)])


async def test_league_comparison_checks_direction_and_does_not_borrow_a_different_scope(runtime):
    await _seed_league(runtime)
    await _direct(
        runtime,
        [
            (
                f"Is Towns' three point percentage {direction} league average this season?",
                (answer, "25.0%", "5.0 percentage points below", "league", "30.0%"),
            )
            for direction, answer in (("above", "No"), ("below", "Yes"))
        ],
        [
            (
                "How many percentage points below league average was Towns' 3P% this season?",
                ("5.0 percentage points below", "30.0%"),
            ),
        ],
        [
            (
                "How did Brunson's playoff three point percentage compare to league average?",
                ("playoff", "no attempts"),
            ),
        ],
        [
            (
                "Was Towns' true shooting percentage above league average this season?",
                ("Yes", "80.3%", "26.3 percentage points above", "league", "54.0%"),
            ),
        ],
        [
            (
                "Was Towns' three point percentage at home below league average?",
                ("25.0%", "home", "can't", "league"),
            ),
        ],
    )


async def test_derived_followups_use_the_same_metric_and_filtered_games(runtime):
    await seed_measure_sets(runtime.url)
    await _direct(
        runtime,
        [
            (
                "How many points did Brunson average against Boston this season?",
                ("20.0 points per game", "1 appearance", "BOS", "Brunson"),
            ),
            ("What is that per 36 minutes?", ("Brunson", "21.2 points per 36", "BOS")),
        ],
        [
            ("What was Brunson's PPG this season?", ("25.0 points per game",)),
            ("What is that per 36 minutes?", ("Brunson", "25.7 points per 36")),
            ("And Towns?", ("Towns", "19.1 points per 36")),
            ("Same thing for rebounds?", ("Towns", "11.3 rebounds per 36")),
        ],
        [
            ("What is Towns' three point percentage this season?", ("25.0%",)),
            ("How does that compare to league average?", ("Towns", "25.0%", "league", "can't")),
        ],
        [
            (
                "How many regular-season games did Brunson score at least 40 points in?",
                ("0 of", "at least 40 points"),
            ),
            ("What were his assists per 36 minutes in those games?", ("no observed appearances",)),
        ],
    )


async def test_chronological_appearance_and_team_windows_use_different_denominators(runtime):
    await seed_measure_sets(runtime.url)
    # The last box score inserted is now the earliest regular-season game.
    engine = create_async_engine(runtime.url)
    try:
        async with engine.begin() as db:
            await db.execute(
                update(Game)
                .where(Game.nba_game_id == "analytics-3")
                .values(game_date=date(2025, 12, 31))
            )
    finally:
        await engine.dispose()
    await _direct(
        runtime,
        [
            (
                "How many points per 36 minutes did Brunson score in his first 1 appearance "
                "of the regular season?",
                ("Brunson", "30.0 points per 36", "1 appearance"),
            ),
        ],
        [
            (
                "What was Brunson's share of team points in his last two "
                "regular season appearances?",
                ("Brunson", "24.9%", "50 of 201"),
            ),
        ],
        [
            (
                "What was Brunson's share of team points in the Knicks' last two "
                "regular season games?",
                ("Brunson", "9.0%", "20 of 223"),
            ),
        ],
        [
            (
                "How many made free throws did the Knicks average per game this season?",
                ("8.0 made free throws per game", "3 games"),
            ),
        ],
    )
