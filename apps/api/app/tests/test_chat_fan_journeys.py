"""Public chat surface. Fixture results are not real Knicks season claims."""

from __future__ import annotations

import re
from datetime import date

import httpx
import pytest
from app.models.box_score import PlayerGameStat
from app.models.game import Game
from app.models.game_event import GameEvent
from app.models.player import Player
from app.tests.support.chat_client import (
    current,
    message,
    plan,
    public_only,
    runtime,
    settled,
    state,
    text_call,
    token,
    turn,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

__all__ = ["runtime"]


async def seed(runtime):
    engine = create_async_engine(runtime.url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            first = (await db.scalars(select(Game).where(Game.nba_game_id == "analytics-1"))).one()
            player = (
                await db.scalars(select(Player).where(Player.full_name == "Jalen Brunson"))
            ).one()
            db.add(
                GameEvent(
                    game_id=first.id,
                    sequence=1,
                    period=1,
                    clock="08:22",
                    team_id="NYK",
                    player_id=player.id,
                    event_type="made_shot",
                    description="Brunson driving layup",
                    home_score=9,
                    away_score=8,
                )
            )
            for day, phase, points, minutes, threes in [
                *((day, "regular", 25, 36, 6) for day in range(8, 13)),
                *((day, "regular", 20, 24, 4) for day in range(20, 25)),
                (26, "playoffs", 18, 30, 3),
                (27, "playoffs", 22, 30, 3),
            ]:
                game = Game(
                    release_id=first.release_id,
                    nba_game_id=f"fan-{day}",
                    season=first.season,
                    game_date=date(2026, 2, day),
                    home_team_id="NYK",
                    away_team_id="BOS",
                    home_score=110,
                    away_score=95 if day < 20 else 120,
                    status="final",
                    season_type=phase,
                )
                db.add(game)
                await db.flush()
                db.add(
                    PlayerGameStat(
                        release_id=first.release_id,
                        game_id=game.id,
                        player_id=player.id,
                        team_id="NYK",
                        minutes=minutes,
                        points=points,
                        assists=7,
                        rebounds=8 if day < 20 else 4,
                        field_goals_attempted=2 * threes,
                        three_pointers_attempted=threes,
                        three_pointers_made=threes // 2,
                    )
                )
    finally:
        await engine.dispose()


async def exchange(client, headers, question, revision):
    command = message(question, revision)
    events = await turn(client, headers, command)
    public_only(events)
    saved = await current(client, headers)
    assert saved == settled(events)
    reply = saved["exchanges"][-1]["reply"]
    assert reply["status"] == "complete", reply
    assert reply["text"] == "".join(v["text"] for k, v in events if k == "delta")
    assert "[[" not in reply["text"]
    assert settled(await turn(client, headers, command)) == saved
    return reply["text"], saved["revision"]


async def test_hidden_shot_shift_does_not_turn_break_into_a_player(runtime):
    await seed(runtime)
    engine = create_async_engine(runtime.url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            player = (
                await db.scalars(select(Player).where(Player.full_name == "Karl-Anthony Towns"))
            ).one()
            games = await db.scalars(
                select(Game).where(Game.nba_game_id.like("fan-%"), Game.season_type == "regular")
            )
            for game in games:
                db.add(
                    PlayerGameStat(
                        release_id=game.release_id,
                        game_id=game.id,
                        player_id=player.id,
                        team_id="NYK",
                        minutes=30,
                        points=18,
                        field_goals_attempted=10,
                        three_pointers_attempted=3 if game.game_date.day < 15 else 6,
                    )
                )
    finally:
        await engine.dispose()
    await plan(runtime, [text_call("[[f1]]")])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        answer, _ = await exchange(
            client,
            token(),
            "Who made the biggest change after the break that their scoring average hides?",
            0,
        )
    assert "Karl-Anthony Towns" in answer and "18" in answer
    prior_share = round(100 * (3 * 4 + 5 * 3) / (3 * 12 + 5 * 10), 2)
    assert f"{prior_share:g}%" in answer and "60%" in answer and "regular" in answer


@pytest.mark.parametrize(
    "draft",
    [
        "We should have kept Brunson instead of trading for a younger guard.",
        "The Knicks traded Brunson for a center.",
        "Hart was waived in March.",
        "We pushed Brunson too hard in that final stretch against the Lakers.",
    ],
)
async def test_opinion_does_not_publish_unverified_events(runtime, draft):
    opinion = "I'd let Hart attack a scrambling defense before it can get set."
    await plan(runtime, [text_call(draft), text_call(opinion)])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        answer, _ = await exchange(client, token(), "Give me your most unpopular Knicks take", 0)
    assert answer == opinion


@pytest.mark.parametrize(
    "proposal",
    [
        "If we traded Brunson, who would create a shot late?",
        "I'd trade a pick for a switchable wing.",
        "They traded baskets until the defense adjusted.",
        "I'd use Hart to screen against the Lakers.",
    ],
)
async def test_trade_hypotheticals_and_basketball_language_stay_open(runtime, proposal):
    await plan(runtime, [text_call(proposal)])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        answer, _ = await exchange(client, token(), "What would you change about the roster?", 0)
    assert answer == proposal


@pytest.mark.parametrize(
    ("guess", "result"),
    [("Jalen Brunson", "Right"), ("Was it Brunson?", "Right"), ("KAT", "Not quite")],
)
async def test_quiz_answer_checks_the_player_before_the_next_topic(runtime, guess, result):
    await seed(runtime)
    question = "Who led the Knicks in total points in the regular season?"
    await plan(runtime, [])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        headers = token()
        challenge, rev = await exchange(client, headers, "Quiz me on the season", 0)
        assert challenge == question
        answer, rev = await exchange(client, headers, guess, rev)
        assert answer.startswith(result), answer
        assert "Jalen Brunson" in answer and "275" in answer and "points" in answer
        await plan(runtime, [text_call("I like his footwork.")])
        take, _ = await exchange(client, headers, "What's your take on Brunson?", rev)
        assert take == "I like his footwork."


async def test_playoff_filter_preserves_the_measure_and_separates_live_injury(runtime):
    await seed(runtime)
    await plan(runtime, [text_call("[[f1]]") for _ in range(5)])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        headers = token()
        _, rev = await exchange(
            client,
            headers,
            "What changed in Brunson's shot mix from his first five to last five "
            "regular-season appearances in February?",
            0,
        )
        meaning, rev = await exchange(client, headers, "Why does that matter?", rev)
        playoffs, rev = await exchange(client, headers, "Just the playoffs now.", rev)
        limit, rev = await exchange(client, headers, "Does this mean he got better?", rev)
        mixed, _ = await exchange(
            client, headers, "Is he hurt today, and how did he do in the playoffs?", rev
        )
    assert "share" in meaning and "same" in meaning and "accuracy" not in meaning
    assert "Brunson" in playoffs and "50%" in playoffs and "12" in playoffs
    assert "playoff" in playoffs and "2 games" in playoffs and "points per game" not in playoffs
    assert "small" in limit and "2 games" in limit
    assert "injury" in mixed and "Brunson" in mixed and "playoff" in mixed and "50%" in mixed


async def test_plain_explanation_keeps_both_directions_without_making_up_a_cause(runtime):
    await seed(runtime)
    await plan(runtime, [text_call("[[f1]]") for _ in range(3)])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        headers = token()
        _, rev = await exchange(
            client,
            headers,
            "What changed in Brunson's shot mix from his first five to last five "
            "regular-season appearances in February?",
            0,
        )
        _, rev = await exchange(client, headers, "Was he just playing fewer minutes?", rev)
        plain, _ = await exchange(client, headers, "Can you put that in plain English?", rev)
    assert "Brunson" in plain and "fewer minutes" in plain
    assert "same share" in plain and "because" not in plain and "%" not in plain


async def test_sample_followup_is_bound_to_the_visible_comparison(runtime):
    await seed(runtime)
    await plan(runtime, [text_call("[[f1]]"), text_call("[[f1]]")])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        headers = token()
        _, rev = await exchange(
            client,
            headers,
            "What changed in Brunson's shot mix from his first five to last five "
            "regular-season appearances in February?",
            0,
        )
        detail, _ = await exchange(client, headers, "Show me the numbers behind that.", rev)
        assert "Brunson" in detail and "60" in detail and "40" in detail and "shot" in detail
        assert "wins" not in detail


async def test_standalone_reference_variants_and_unissued_facts(runtime):
    await plan(
        runtime,
        [
            text_call("[f1]"),
            text_call("[f1] [f2]"),
            text_call("[f999]"),
            text_call("[[f1]]"),
        ],
    )
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        headers = token()
        points, rev = await exchange(
            client, headers, "What do you think of Brunson's points on January 1, 2026?", 0
        )
        record, rev = await exchange(
            client, headers, "What do you think of the Knicks record in January 2026?", rev
        )
        repaired, _ = await exchange(
            client, headers, "What do you think of Brunson's points on January 3, 2026?", rev
        )
    assert "20 points" in points and "30 points" in repaired
    assert "3" in record and "0" in record and "wins" in record and "losses" in record
    assert all("[f" not in text for text in [points, record, repaired])
    assert len((await state(runtime))["requests"]) == 4


async def test_both_results_survive_metric_change_and_new_window(runtime):
    await seed(runtime)
    await plan(runtime, [text_call("[[f1]]") for _ in range(4)])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        headers = token()
        points, rev = await exchange(
            client, headers, "Compare Brunson's points in wins vs losses in February.", 0
        )
        boards, rev = await exchange(client, headers, "What about his rebounds?", rev)
        first_last, rev = await exchange(
            client,
            headers,
            "Compare Brunson points in his first 5 versus last 5 games in February "
            "of the regular season.",
            rev,
        )
        share, _ = await exchange(
            client, headers, "What percentage of Brunson's shots were threes in February?", rev
        )
    for answer in [points, boards]:
        assert "wins" in answer and "losses" in answer and "Brunson" in answer, answer
    assert "8" in boards and "4" in boards and "rebounds" in boards.lower()
    assert "first 5" in first_last and "last 5" in first_last
    assert "25" in first_last and "20" in first_last
    assert "50%" in share and "attempt" in share.lower(), share


async def test_last_appearances_count_makes_not_percentage_or_team_games(runtime):
    await seed(runtime)
    await plan(runtime, [text_call("[[f1]]")])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        answer, _ = await exchange(
            client, token(), "How many threes did Brunson make in his last five appearances?", 0
        )
    assert "10 made threes" in answer and "5 appearances" in answer, answer


async def test_direct_comparison_publishes_both_players_together(runtime):
    await plan(runtime, [])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        headers = token()
        question = "Compare Brunson and Towns as scorers this season."
        events = await turn(client, headers, message(question))
        saved = await current(client, headers)
    assert saved == settled(events)
    reply = saved["exchanges"][-1]["reply"]
    assert reply["status"] == "complete", reply
    assert "Brunson" in reply["text"] and "Towns" in reply["text"]
    assert not (await state(runtime))["requests"]


async def test_opponent_comparison_keeps_record_margin_and_games_together(runtime):
    await seed(runtime)
    engine = create_async_engine(runtime.url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            for game in await db.scalars(select(Game).where(Game.nba_game_id.like("analytics-%"))):
                game.away_team_id = "TOR"
    finally:
        await engine.dispose()
    await plan(runtime, [text_call("[[f1]]")])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        text, _ = await exchange(
            client, token(), "Did the Knicks play better against Boston or Toronto?", 0
        )
    assert re.search(r"BOS.*5-5.*10 games.*\+2\.5", text), text
    assert re.search(r"TOR.*3-0.*3 games.*\+12\.0", text), text
    assert "regular season" in text and "(s)" not in text


async def test_question_changes_phase_then_metric_without_losing_total(runtime):
    await seed(runtime)
    await plan(runtime, [text_call("[[f1]]") for _ in range(3)])
    headers = token()
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as c:
        regular, rev = await exchange(
            c, headers, "How many points did Brunson score in the regular season?", 0
        )
        playoffs, rev = await exchange(c, headers, "What about in the playoffs?", rev)
        assists, _ = await exchange(c, headers, "And how many assists?", rev)
    for answer, stat in [
        (regular, r"275(?:\.0)? points"),
        (playoffs, r"40(?:\.0)? points"),
        (assists, r"14(?:\.0)? assists"),
    ]:
        assert "Jalen Brunson" in answer and re.search(stat, answer), answer
    assert "playoff" in assists.lower() and "per appearance" not in assists


async def test_play_then_score_keeps_same_game_without_tool_jargon(runtime):
    await seed(runtime)
    await plan(runtime, [text_call("[[f1]]"), text_call("[[f1]]")])
    headers = token()
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as c:
        play, rev = await exchange(
            c, headers, "Give me one actual play against Boston on January 1, 2026.", 0
        )
        score, _ = await exchange(c, headers, "What was the final score of that game?", rev)
    assert "08:22" in play and "driving layup" in play
    assert "111" in score and "100" in score and "2026-01-01" in score


async def test_shot_selection_then_minutes_uses_same_appearances(runtime):
    await seed(runtime)
    await plan(runtime, [text_call("[[f1]]"), text_call("[[f1]]")])
    headers = token()
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as c:
        shots, rev = await exchange(
            c,
            headers,
            "What changed in Brunson's shot mix from his first five to last five "
            "regular-season appearances in February?",
            0,
        )
        minutes, _ = await exchange(c, headers, "Was he just playing fewer minutes?", rev)
    assert "50%" in shots and "per 36" in shots.lower(), shots
    assert "36" in minutes and "24" in minutes and "minutes" in minutes.lower(), minutes
    assert "points" not in minutes.lower()


@pytest.mark.parametrize(
    "question",
    [
        "Were we really contenders?",
        "Why is Hart so important?",
        "Give me your most unpopular Knicks take",
    ],
)
async def test_basketball_judgment_not_an_automatic_stat_check(runtime, question):
    await plan(
        runtime, [text_call("I like Hart on the floor. He turns a loose ball into a fast break.")]
    )
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as c:
        events = await turn(c, token(), message(question))
    assert not any(k == "checking" for k, _ in events)
    assert "fast break" in settled(events)["exchanges"][0]["reply"]["text"]
    assert len((await state(runtime))["requests"]) == 1
