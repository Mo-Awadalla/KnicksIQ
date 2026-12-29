"""A fan can ask for both a measurement and an opinion. Neither may erase the other."""

import httpx
from app.models.box_score import PlayerGameStat
from app.models.game import Game
from app.tests.support.chat_client import (
    current,
    message,
    plan,
    runtime,
    settled,
    state,
    text_call,
    token,
    turn,
)
from app.tests.test_chat_measure_set_http import seed_measure_sets
from app.tests.test_chat_question_fidelity_http import conversation
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

__all__ = ["runtime"]


async def unequal_samples(runtime):
    from datetime import date

    await seed_measure_sets(runtime.url)
    engine = create_async_engine(runtime.url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            player = (
                await db.scalars(select(PlayerGameStat).where(PlayerGameStat.points == 35))
            ).one()
            for phase, day, points, assists in (
                ("regular", date(2026, 2, 3), 20, 2),
                ("playoffs", date(2026, 5, 3), 22, 5),
            ):
                game = Game(
                    nba_game_id=f"added-{phase}",
                    release_id=player.release_id,
                    game_date=day,
                    season="2025-26",
                    home_team_id="NYK",
                    away_team_id="BOS",
                    home_score=103,
                    away_score=100,
                    status="final",
                    season_type=phase,
                )
                db.add(game)
                await db.flush()
                db.add(
                    PlayerGameStat(
                        game_id=game.id,
                        player_id=player.player_id,
                        release_id=player.release_id,
                        team_id="NYK",
                        minutes=35,
                        points=points,
                        assists=assists,
                    )
                )
    finally:
        await engine.dispose()


async def test_scoped_facts_and_a_take_survive_in_either_order_and_anchor_a_followup(runtime):
    await unequal_samples(runtime)
    take = "I'd still run the first action through him and let him read the help."
    for question in (
        "How many assists per game did Brunson average against Boston in the regular season, "
        "and would you run the offense through him?",
        "Would you run the offense through Brunson? How many assists per game did he average "
        "against Boston in the regular season?",
    ):
        reply, later = await conversation(
            runtime, question, "And in the playoffs?", calls=[text_call(take)]
        )
        assert "Brunson" in reply and "2.0 assists" in reply and "BOS" in reply, reply
        assert take in reply and "5.0 assists" not in reply, reply
        assert "7.0 assists" in later and "playoff" in later and "Brunson" in later, later
        assert "14 assists" not in later and "9 assists" not in later, later
        assert len((await state(runtime))["requests"]) == 1


async def test_a_one_game_phase_still_identifies_the_requested_average(runtime):
    await seed_measure_sets(runtime.url)
    _, answer = await conversation(
        runtime,
        "What did Brunson average in assists against Boston in the regular season?",
        "And in the playoffs?",
    )
    assert "9.0 assists per game" in answer and "playoff" in answer and "BOS" in answer, answer


async def test_a_compared_result_is_required_once_even_if_a_draft_omits_or_repeats_it(runtime):
    await unequal_samples(runtime)
    take = "I'd stick with his usual minutes. That sample is too small to set a rotation."
    for draft in (take, "[[f1]] " + take):
        [reply] = await conversation(
            runtime,
            "Does Brunson score more at home than away? Should we change his minutes?",
            calls=[text_call(draft)],
        )
        assert reply.startswith("No") and take in reply, reply
        assert reply.count("20.0 points per game") == 1, reply
        assert reply.count("30.0 points per game") == 1, reply
        assert len((await state(runtime))["requests"]) == 1
    [total] = await conversation(runtime, "Did Brunson score more total points at home than away?")
    assert total.startswith("Yes") and "40 total points" in total and "30 total points" in total


async def test_failed_opinion_keeps_the_checked_part_without_claiming_completion(runtime):
    await seed_measure_sets(runtime.url)
    await plan(runtime, [{"status": 503}])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        auth = token()
        command = message(
            "What was Towns' free throw percentage in the regular season? "
            "Would you keep him on the floor late?"
        )
        events = await turn(client, auth, command)
        snapshot = settled(events)
        reply = snapshot["exchanges"][-1]["reply"]
        assert reply["status"] == "interrupted" and "unavailable" == reply["reason"], reply
        assert reply["text"] == "".join(p["text"] for k, p in events if k == "delta")
        assert "75.0%" in reply["text"], reply
        assert snapshot == await current(client, auth) == settled(await turn(client, auth, command))
        assert len((await state(runtime))["requests"]) == 1


async def test_unresolved_measure_is_not_replaced_by_a_take_or_a_guessed_game(runtime):
    await seed_measure_sets(runtime.url)
    [reply] = await conversation(
        runtime,
        "How many points did Brunson score in that game? Would you have sat him?",
        calls=[text_call("I'd sit him.")],
    )
    assert "?" in reply and "game" in reply.lower() and "sit him" not in reply, reply
    assert not (await state(runtime))["requests"]
