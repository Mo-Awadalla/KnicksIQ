"""A completed turn must answer the scope the fan asked about."""

import httpx
import pytest
from app.models.game import Game
from app.models.game_event import GameEvent
from app.models.report import Report
from app.tests.support.chat_client import plan, runtime, state, text_call, token
from app.tests.support.play_calls import action
from app.tests.test_chat_fan_journeys import exchange
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

__all__ = ["runtime"]


@pytest.mark.parametrize(
    ("message", "terms"),
    [
        ("How many back-to-backs did they win?", ("both", "second")),
        ("Which Boston game do you mean?", ("2026-01-01", "2026-01-03")),
        ("What happened in the 4Q against BOS?", ("q4", "date")),
        ("Which drought cost us the Boston game?", ("drought", "game", "prove")),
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


@pytest.mark.parametrize(
    "question",
    [
        "What was the score?",
        "Tell me more about the final possession.",
        "What changed after halftime against Boston?",
        "What happened agianst the Celts?",
    ],
)
async def test_game_clarification_does_not_demand_an_unneeded_interval(runtime, question):
    await plan(runtime, [])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        answer, _ = await exchange(client, token(), question, 0)
    assert "game" in answer.lower() and "date" in answer.lower() and "?" in answer
    assert not any(term in answer.lower() for term in ("quarter", "interval", "clock")), answer


@pytest.mark.parametrize("corrected", [False, True])
async def test_key_stretch_is_an_example_not_proof_of_the_outcome(runtime, corrected):
    engine = create_async_engine(runtime.url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            game = (await db.scalars(select(Game).where(Game.nba_game_id == "analytics-1"))).one()
            db.add(
                Report(
                    game_id=game.id,
                    release_id=game.release_id,
                    title="Boston at New York",
                    reviewed=True,
                    turning_point=(
                        "Selected scoring interval: NYK scored 7 points and allowed 2 points "
                        "from Q3 09:57 to Q3 08:13 (events 2-4, inclusive)."
                    ),
                )
            )
            for n, (clock, home, away) in enumerate(
                [
                    ("10:21", 53, 52),
                    ("09:57", 56, 52),
                    ("09:18", 54 if corrected else 58, 54),
                    ("08:13", 60, 54),
                ],
                1,
            ):
                db.add(
                    GameEvent(
                        game_id=game.id,
                        sequence=n,
                        period=3,
                        clock=clock,
                        event_type="made_shot",
                        home_score=home,
                        away_score=away,
                    )
                )
    finally:
        await engine.dispose()
    await plan(runtime, [])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        answer, _ = await exchange(
            client, token(), "What was the key sequence in the Boston win on January 1, 2026?", 0
        )
    assert "?" in answer
    if corrected:
        assert "09:57" not in answer and "7-2" not in answer
    else:
        assert all(term in answer for term in ("09:57", "08:13", "7-2", "prove")), answer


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
    take = "I'd protect the paint first."
    questions = [
        "Should the Knicks run a zone?",
        "What is your take on our worst third quarter?",
        "Why is Hart so important?",
    ]
    await plan(runtime, [text_call(action("defend", "zone")), text_call(take), text_call(take)])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        for question in questions:
            answer, _ = await exchange(client, token(), question, 0)
            if "zone" in question:
                assert "zone" in answer and "paint" in answer
            else:
                assert answer == take
    assert len((await state(runtime))["requests"]) == len(questions)
