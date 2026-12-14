"""Analyst lookup keeps the requested measure separate from its game population."""

import json

import httpx
import pytest
from app.models.box_score import TeamGameStat
from app.models.game import Game
from app.services.query_resolution import resolve_query
from app.tests.support.chat_client import plan, runtime, state, text_call, token
from app.tests.test_chat_fan_journeys import exchange
from app.tests.test_chat_population_http import lookup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

__all__ = ["runtime"]


async def _answer(runtime, question):
    await plan(runtime, [lookup(question, 0), text_call("[[f1]]")])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        answer, _ = await exchange(client, token(), "Can you check the archive for me?", 0)
    return answer


async def _scope_games(runtime):
    engine = create_async_engine(runtime.url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            games = {
                game.nba_game_id: game
                for game in await db.scalars(
                    select(Game).where(Game.nba_game_id.like("analytics-%"))
                )
            }
            games["analytics-2"].away_score = 120
            games["analytics-3"].home_team_id = "BOS"
            games["analytics-3"].away_team_id = "NYK"
            games["analytics-3"].home_score = 100
            games["analytics-3"].away_score = 113
    finally:
        await engine.dispose()


async def test_record_used_as_verb_keeps_player_total(runtime):
    answer = await _answer(
        runtime,
        "How many rebounds did Karl-Anthony Towns record against Boston in the regular season?",
    )
    assert "Karl-Anthony Towns" in answer and "30 rebounds" in answer, answer
    assert "3 appearances" in answer and "BOS" in answer, answer


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        ("win percentage", "111.5"),
        ("loss percentage", "111.5"),
        ("wins", "111.0"),
        ("losses", "112.0"),
    ],
)
async def test_outcome_rate_is_not_a_game_filter(runtime, words, expected):
    await _scope_games(runtime)
    measure = f"and {words} " if "percentage" in words else f"in {words} "
    answer = await _answer(
        runtime,
        f"What were the Knicks' points per game {measure}at home in the regular season?",
    )
    assert "home" in answer, answer
    if "percentage" in words:
        assert f"{expected} points per game" in answer, answer
        assert f"50.0% {words} (1 of 2)" in answer, answer
    else:
        assert f"Knicks points per game: {expected}" in answer, answer
        assert "1 archived games" in answer, answer


async def test_resolver_keeps_typed_operation_and_exact_game_population(runtime):
    await _scope_games(runtime)
    engine = create_async_engine(runtime.url)
    try:
        async with async_sessionmaker(engine)() as db:
            rows = await db.execute(
                select(Game.nba_game_id, Game.id).where(Game.nba_game_id.like("analytics-%"))
            )
            ids = {nba_id: game_id for nba_id, game_id in rows.tuples()}
            queries = [
                (
                    "How many rebounds did Karl-Anthony Towns record against Boston on 2026-01-02?",
                    "player_metric",
                    None,
                    {"analytics-2"},
                ),
                (
                    "Points per game and win percentage at home in the regular season",
                    "points_average",
                    None,
                    {"analytics-1", "analytics-2"},
                ),
                (
                    "Points per game in losses at home in the regular season",
                    "points_average",
                    "L",
                    {"analytics-2"},
                ),
            ]
            for question, operation, result, games in queries:
                scope = await resolve_query(db, question, intent="analyst")
                assert scope.operation == operation, scope
                assert scope.game_result == result, scope
                assert set(scope.game_ids) == {ids[game] for game in games}, scope
    finally:
        await engine.dispose()


async def test_missing_three_point_rows_never_turn_a_cutoff_into_points(runtime):
    question = "In how many regular-season games did the Knicks make at least 15 threes?"
    await plan(runtime, [lookup(question, 0), text_call("I can't verify that cutoff.")])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        await exchange(client, token(), "Can you check the archive for me?", 0)
    transcript = (await state(runtime))["requests"][-1]["messages"]
    result = next(json.loads(item["content"]) for item in transcript if item["role"] == "tool")
    assert result["status"] == "unsupported", result


async def test_supported_three_point_cutoff_counts_the_right_games(runtime):
    engine = create_async_engine(runtime.url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            games = await db.scalars(
                select(Game).where(Game.nba_game_id.like("analytics-%")).order_by(Game.id)
            )
            for game, made in zip(games, (14, 15, 8), strict=True):
                db.add(
                    TeamGameStat(
                        release_id=game.release_id,
                        game_id=game.id,
                        team_id="NYK",
                        points=game.home_score,
                        three_pointers_made=made,
                        three_pointers_attempted=30,
                    )
                )
    finally:
        await engine.dispose()
    answer = await _answer(
        runtime, "In how many regular-season games did the Knicks make at least 15 threes?"
    )
    assert "1 of 3 games with at least 15 made three-pointers" in answer, answer


async def test_scoring_verb_still_implies_points_cutoff(runtime):
    answer = await _answer(
        runtime, "How many regular-season games did the Knicks score at least 112?"
    )
    assert "2 of 3" in answer and "at least 112 points" in answer, answer
