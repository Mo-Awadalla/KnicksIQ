"""Answers computed by code from a plan the model wrote, through the real HTTP app."""

import json

import pytest
from app.conversation.writer import ATTEMPTS
from app.tests.support.chat_client import (
    client_for,
    exchange,
    message,
    plan,
    plan_call,
    public_only,
    retry_of,
    runtime,
    settled,
    state,
    text_call,
    token,
    turn,
)
from app.tests.support.conversation_runtime import database_command
from app.tests.support.player_archive import february_games
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

__all__ = ["runtime"]

UNSURE = "I don't have checked numbers for that one, so I won't guess."
PLAYER_GAMES = """
    SELECT s.points, s.three_pointers_made AS made, s.three_pointers_attempted AS taken,
           g.season_type, g.home_score - g.away_score AS margin
    FROM player_game_stats s
    JOIN players p ON p.id = s.player_id
    JOIN games g ON g.id = s.game_id
    JOIN dataset_releases r ON r.id = g.release_id AND r.status = 'active'
    WHERE p.full_name = 'Jalen Brunson' AND s.minutes > 0
"""


async def figure(runtime, sql):
    """The expected answer, worked out by the database and not by the app."""
    engine = create_async_engine(runtime.url)
    try:
        async with engine.connect() as connection:
            return (await connection.execute(text(sql))).scalar_one()
    finally:
        await engine.dispose()


async def average(runtime, where):
    return await figure(runtime, f"SELECT avg(points * 1.0) FROM ({PLAYER_GAMES}) b WHERE {where}")


def scoring(*where, **query):
    return {
        "want": "Brunson points per game",
        "queries": [
            {
                "id": "a",
                "rows": "player_games",
                "where": ["player=='Brunson'", *where],
                "select": {"points": "avg(points)", "games": "count()"},
                **query,
            }
        ],
    }


async def test_code_computes_the_figure_and_the_follow_up_changes_that_plan(runtime):
    await february_games(runtime.url)
    season = await average(runtime, "season_type = 'regular'")
    losses = await average(runtime, "season_type = 'regular' AND margin < 0")
    threes = await figure(
        runtime,
        f"SELECT 100.0 * sum(made) / sum(taken) FROM ({PLAYER_GAMES}) b "
        "WHERE season_type = 'regular' AND margin < 0",
    )
    assert season != losses
    shooting = scoring("not won", select={"pct": "pct(threes, threes_att)"})
    await plan(
        runtime,
        [
            plan_call(scoring()),
            plan_call(scoring("not won")),
            plan_call(shooting),
            text_call("Brunson is at {a.points} a night."),
            text_call("In losses it's {a.points}."),
            text_call("He hits {a.pct} of his threes in those."),
        ],
    )
    async with client_for(runtime) as client:
        headers = token()
        first, revision = await exchange(client, headers, "What is Brunson averaging?")
        assert first == f"Brunson is at {season:.1f} a night."
        second, revision = await exchange(client, headers, "What about in losses?", revision)
        assert second == f"In losses it's {losses:.1f}."
        third, _ = await exchange(client, headers, "And his three-point shooting?", revision)
        assert third == f"He hits {threes:.1f}% of his threes in those."
    seen = await state(runtime)
    assert len(seen["plan_requests"]) == len(seen["requests"]) == 3
    asked = seen["plan_requests"][1]["messages"][1:]
    assert [m["role"] for m in asked] == ["user", "assistant", "user"]
    assert asked[0]["content"] == "What is Brunson averaging?"
    earlier = json.loads(asked[1]["content"])
    assert earlier["queries"][0]["where"] == ["player=='Brunson'"]
    assert first in asked[2]["content"] and asked[2]["content"].endswith("What about in losses?")
    latest = seen["plan_requests"][2]["messages"]
    assert json.loads(latest[4]["content"])["queries"][0]["where"][-1] == "not won"
    writing = seen["requests"][1]["messages"]
    assert [m["content"] for m in writing[1:]] == [
        "What is Brunson averaging?",
        first,
        "What about in losses?",
    ]


async def test_a_plan_that_cannot_run_is_repaired_with_the_exact_error(runtime):
    broken = scoring(select={"points": "avg(pointz)"})
    await plan(
        runtime,
        [
            text_call("not json") | {"stage": "planner"},
            plan_call(broken),
            plan_call(scoring()),
            text_call("He's at {a.points}."),
        ],
    )
    expected = await average(runtime, "season_type = 'regular'")
    async with client_for(runtime) as client:
        answer, _ = await exchange(client, token(), "What is Brunson averaging?")
    assert answer == f"He's at {expected:.1f}."
    requests = (await state(runtime))["plan_requests"]
    assert len(requests) == 3
    rejected, problem = requests[1]["messages"][-2:]
    assert rejected == {"role": "assistant", "content": "not json"}
    assert "That was not one JSON object" in problem["content"]
    rejected, problem = requests[2]["messages"][-2:]
    assert json.loads(rejected["content"]) == broken
    assert "a: Unknown field pointz. These rows have:" in problem["content"]


async def test_three_failed_plans_give_an_honest_reply_without_a_figure(runtime):
    broken = scoring(select={"points": "avg(pointz)"})
    honest = "I couldn't work that one out. Ask me for his scoring average instead."
    await plan(
        runtime,
        [
            *[plan_call(broken)] * 6,
            text_call(honest),
            *[text_call("He averages 27.4.")] * ATTEMPTS,
        ],
    )
    async with client_for(runtime) as client:
        first, _ = await exchange(client, token(), "What is Brunson averaging?")
        seen = await state(runtime)
        assert len(seen["plan_requests"]) == 3 and len(seen["requests"]) == 1
        assert "Nothing could be calculated" in seen["requests"][0]["messages"][0]["content"]
        assert first == honest
        second, _ = await exchange(client, token(), "What is Brunson averaging?")
    assert second == UNSURE
    seen = await state(runtime)
    assert len(seen["plan_requests"]) == 6 and len(seen["requests"]) == 1 + ATTEMPTS


@pytest.mark.parametrize(
    ("draft", "problem"),
    [
        ("He averages 27.4.", "27.4 is not a figure you were given"),
        ("He averages {a.average}.", "is not one of the tags you were given"),
        ("", "that was empty"),
    ],
)
async def test_a_bad_draft_is_retried_then_dropped_but_the_figure_still_arrives(
    runtime, draft, problem
):
    expected = await average(runtime, "season_type = 'regular'")
    question = "What is Brunson averaging?"
    await plan(
        runtime,
        [
            *[plan_call(scoring())] * 2,
            text_call(draft),
            text_call("Right, {a.points} a night."),
            *[text_call(draft)] * ATTEMPTS,
        ],
    )
    async with client_for(runtime) as client:
        fixed, _ = await exchange(client, token(), question)
        assert fixed == f"Right, {expected:.1f} a night."
        correction = (await state(runtime))["requests"][1]["messages"][-1]["content"]
        assert problem in correction
        dropped, _ = await exchange(client, token(), question)
    assert f"Points: {expected:.1f}." in dropped
    assert "27.4" not in dropped and "{" not in dropped
    assert len((await state(runtime))["requests"]) == 2 + ATTEMPTS


async def test_a_clarifying_question_is_the_reply(runtime):
    question = "Do you mean this season or the playoffs?"
    await plan(
        runtime, [plan_call({"ask": question}), plan_call(scoring()), text_call("{a.points}.")]
    )
    expected = await average(runtime, "season_type = 'regular'")
    async with client_for(runtime) as client:
        headers = token()
        reply, revision = await exchange(client, headers, "How's he been?")
        assert reply == question
        assert not (await state(runtime))["requests"]
        answer, _ = await exchange(client, headers, "This season, Brunson.", revision)
    assert answer == f"{expected:.1f}."
    follow_up = (await state(runtime))["plan_requests"][1]["messages"][-1]["content"]
    assert question in follow_up


async def test_missing_data_reaches_the_writer_as_missing(runtime):
    await plan(
        runtime,
        [plan_call({"cannot": "player salaries"}), text_call("I don't have salaries, sorry.")],
    )
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), "What does Brunson make?")
    assert reply == "I don't have salaries, sorry."
    brief = (await state(runtime))["requests"][0]["messages"][0]["content"]
    assert "isn't in the data: player salaries" in brief


@pytest.mark.parametrize("stage", ["planner", "writer"])
async def test_a_provider_outage_at_either_stage_is_unavailable_and_retryable(runtime, stage):
    down = {"stage": stage, "status": 503}
    plans = [plan_call(scoring())] * (1 if stage == "planner" else 2)
    await plan(runtime, [down, *plans, text_call("He's at {a.points}.")])
    expected = await average(runtime, "season_type = 'regular'")
    headers, command = token(), message("What is Brunson averaging?")
    async with client_for(runtime) as client:
        items = await turn(client, headers, command)
        public_only(items)
        assert [name for name, _ in items] == ["accepted", "checking", "settled"]
        saved = settled(items)
        reply = saved["exchanges"][0]["reply"]
        assert (reply["status"], reply["reason"], reply["text"]) == (
            "interrupted",
            "unavailable",
            "",
        )
        finished = settled(await turn(client, headers, retry_of(command, saved)))
    assert finished["exchanges"][0]["reply"]["text"] == f"He's at {expected:.1f}."


async def test_without_a_published_release_no_model_is_asked(runtime):
    await database_command(runtime.url, "UPDATE dataset_releases SET status='staged'")
    await plan(runtime, [text_call("Never requested.")])
    async with client_for(runtime) as client:
        items = await turn(client, token(), message("What is Brunson averaging?"))
    reply = settled(items)["exchanges"][0]["reply"]
    assert (reply["status"], reply["reason"], reply["text"]) == ("interrupted", "unavailable", "")
    seen = await state(runtime)
    assert not seen["plan_requests"] and not seen["requests"]
