"""A completed turn must answer the scope the fan asked about."""

import httpx
import pytest
from app.models.game import Game
from app.tests.support.chat_client import plan, runtime, state, text_call, token
from app.tests.test_chat_fan_journeys import exchange
from sqlalchemy import update
from sqlalchemy.ext.asyncio import create_async_engine

__all__ = ["runtime"]


@pytest.mark.parametrize(
    ("message", "terms"),
    [
        ("How many back-to-backs did they win?", ("both", "second")),
        ("Which Boston game do you mean?", ("2026-01-01", "2026-01-03")),
        ("Who was better?", ("players", "statistic")),
        ("Who was on the floor then?", ("game", "time", "substitution")),
        ("What was their largest scoring run against Boston?", ("game", "unanswered", "margin")),
        ("How did they erase their largest deficit?", ("comeback", "deficit", "interval")),
    ],
)
async def test_clarification_names_the_actual_missing_decision(runtime, message, terms):
    await plan(runtime, [])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        answer, _ = await exchange(client, token(), message, 0)
    assert "?" in answer and all(t in answer.lower() for t in terms), answer
    assert not (await state(runtime))["requests"]


async def test_run_followup_needs_one_game_not_a_season_ranking(runtime):
    await plan(runtime, [])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        headers = token()
        _, rev = await exchange(
            client, headers, "How did the Knicks lose the lead against Boston?", 0
        )
        for question in (
            "How long did that run last?",
            "Why was that stretch decisive?",
            "Was that their worst stretch?",
            "When did the Knicks collapse against Boston?",
            "How did the Knicks answer Boston's late run?",
        ):
            answer, rev = await exchange(client, headers, question, rev)
            assert "game" in answer.lower() and "?" in answer, answer
            assert "rank" not in answer.lower() and "season" not in answer.lower(), answer
        ranked, _ = await exchange(client, headers, "What was their biggest run this season?", rev)
        assert "season" in ranked and "unanswered" in ranked and "lead" in ranked
    assert not (await state(runtime))["requests"]


@pytest.mark.parametrize("playoff_tie", [False, True])
async def test_closest_game_uses_tied_dates_not_an_invented_story(runtime, playoff_tie):
    engine = create_async_engine(runtime.url)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                update(Game).where(Game.nba_game_id == "analytics-3").values(home_score=111)
            )
            if playoff_tie:
                await connection.execute(
                    update(Game)
                    .where(Game.nba_game_id == "analytics-2")
                    .values(away_score=101, season_type="playoffs")
                )
    finally:
        await engine.dispose()
    await plan(runtime, [text_call("Brunson got a clean look late.")])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        for subject in ("closest Knicks game", "closest game", "closest New York Knicks game"):
            answer, _ = await exchange(client, token(), f"Tell the story of the {subject}.", 0)
            assert "2026-01-01" in answer and "2026-01-03" in answer and "?" in answer, answer
            assert ("2026-01-02" in answer) == playoff_tie and "clean look" not in answer, answer
        regular, _ = await exchange(
            client, token(), "Tell the story of the closest Knicks game in the regular season.", 0
        )
        assert "2026-01-01" in regular and "2026-01-03" in regular and "2026-01-02" not in regular
    assert not (await state(runtime))["requests"]


@pytest.mark.parametrize(
    ("question", "terms"),
    [
        ("Describe the Knicks' worst third quarter.", ("fewest", "margin")),
        ("What was their best first quarter?", ("most", "margin")),
        ("What was the key sequence in the Boston win on January 1, 2026?", ("quarter", "time")),
        ("Which was stronger: the Knicks offense or defense?", ("measure", "league")),
    ],
)
async def test_undefined_measure_does_not_turn_into_a_game_story(runtime, question, terms):
    await plan(runtime, [text_call("The defense traveled.")])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        answer, _ = await exchange(client, token(), question, 0)
        assert "?" in answer and all(term in answer.lower() for term in terms), answer
    assert not (await state(runtime))["requests"]


async def test_run_as_a_verb_and_opinions_stay_conversational(runtime):
    take = "I like Hart cutting behind the help."
    questions = [
        "Should the Knicks run a zone?",
        "What is your take on our worst third quarter?",
        "Why is Hart so important?",
    ]
    await plan(runtime, [text_call(take) for _ in questions])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        for question in questions:
            answer, _ = await exchange(client, token(), question, 0)
            assert answer == take
    assert len((await state(runtime))["requests"]) == len(questions)
