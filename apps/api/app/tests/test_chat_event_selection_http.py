"""Synthetic scores; every answer is checked on the public stream, save and replay."""

import httpx
from app.models.game import Game
from app.models.game_event import GameEvent
from app.models.player import Player
from app.tests.support.chat_client import plan, runtime, text_call, token
from app.tests.test_chat_fan_journeys import exchange
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

__all__ = ["runtime"]


async def _seed(runtime, rows, *, away=False):
    engine = create_async_engine(runtime.url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            game = (await db.scalars(select(Game).where(Game.nba_game_id == "analytics-1"))).one()
            if away:
                game.home_team_id, game.away_team_id = "BOS", "NYK"
            brunson = (
                await db.scalars(select(Player).where(Player.full_name == "Jalen Brunson"))
            ).one()
            # The feed sequence, not insertion order or clock alone, orders a dead ball.
            for index, (period, clock, kind, team, text, home, road) in reversed(
                list(enumerate(rows, 1))
            ):
                db.add(
                    GameEvent(
                        game_id=game.id,
                        sequence=index,
                        period=period,
                        clock=clock,
                        event_type=kind,
                        team_id=team,
                        description=text,
                        player_id=brunson.id if team == "NYK" and "Brunson" in text else None,
                        home_score=home,
                        away_score=road,
                    )
                )
    finally:
        await engine.dispose()


async def _ask(runtime, question):
    await plan(runtime, [text_call("[[f1]]")])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        answer, _ = await exchange(client, token(), question, 0)
    return answer


async def test_first_lead_uses_the_scoring_transition_not_the_first_team_basket(runtime):
    await _seed(
        runtime,
        [
            (1, "11:40", "made_shot", "BOS", "White jump shot", 2, 0),
            (1, "11:22", "made_shot", "NYK", "Hart layup", 2, 2),
            (1, "11:03", "foul", "BOS", "Foul on Brown", 0, 0),
            (1, "11:03", "free_throw", "NYK", "Brunson Free Throw 1 of 2", 2, 3),
            (1, "11:03", "free_throw", "NYK", "Brunson Free Throw 2 of 2", 2, 4),
        ],
        away=True,
    )
    for question in (
        "Who gave the Knicks their first lead in Q1 against Boston on January 1, 2026?",
        "On 2026-01-01 against BOS, what scoring play first put New York ahead in quarter 1?",
        "In the Knicks game against BOS on 2026-01-01, describe the scoring play that first "
        "moved New York ahead in quarter 1.",
    ):
        answer = await _ask(runtime, question)
        assert "Q1 11:03" in answer and "Brunson Free Throw 1 of 2" in answer, answer
        assert "NYK 3, BOS 2" in answer and "2 of 2" not in answer, answer


async def test_quarter_lead_changes_remember_the_leader_through_ties_and_empty_scores(runtime):
    await _seed(
        runtime,
        [
            (3, "00:02", "made_shot", "NYK", "Hart layup", 80, 78),
            (4, "12:00", "period_start", None, "Start", 0, 0),
            (4, "11:00", "made_shot", "NYK", "Towns dunk", 82, 78),
            (4, "09:00", "made_shot", "BOS", "White floater", 82, 80),
            (4, "08:00", "made_shot", "BOS", "White jumper", 82, 82),
            (4, "07:00", "made_shot", "BOS", "Brown driving dunk", 82, 84),
            (4, "05:00", "missed_shot", "NYK", "MISS Brunson jumper", 0, 0),
            (4, "03:00", "made_shot", "NYK", "Brunson 3PT jumper", 85, 84),
        ],
    )
    answer = await _ask(
        runtime,
        "When did the Knicks first take the lead in the fourth quarter "
        "against Boston on 2026-01-01?",
    )
    assert "Q4 03:00" in answer and "Brunson" in answer and "BOS 84, NYK 85" in answer, answer
    assert "Towns" not in answer
    changes = await _ask(
        runtime, "How many lead changes were there in Q4 against Boston on 2026-01-01?"
    )
    assert "2 lead changes" in changes.lower(), changes
    first = await _ask(
        runtime, "Who scored on the first lead change of Q4 against Boston on 2026-01-01?"
    )
    assert "Brown driving dunk" in first and "BOS 84, NYK 82" in first, first


async def test_last_basket_stays_in_period_and_ignores_later_free_throws(runtime):
    await _seed(
        runtime,
        [
            (4, "01:24", "made_shot", "NYK", "Brunson pullup jumper", 101, 98),
            (4, "00:09", "missed_shot", "BOS", "MISS White layup", 0, 0),
            (4, "00:09", "rebound", "BOS", "Brown REBOUND", 0, 0),
            (4, "00:09", "made_shot", "BOS", "Brown tip layup", 101, 100),
            (4, "00:09", "free_throw", "BOS", "Brown Free Throw", 101, 101),
            (4, "00:01", "missed_shot", "NYK", "MISS Brunson floater", 0, 0),
            (5, "00:40", "made_shot", "NYK", "Hart driving dunk", 103, 101),
            (5, "00:01", "made_shot", "BOS", "White fadeaway", 103, 103),
            (6, "00:10", "made_shot", "NYK", "Brunson layup", 105, 103),
        ],
    )
    for request, play, score in (
        ("Who hit the last basket of the fourth quarter", "Brown tip layup", "BOS 100, NYK 101"),
        (
            "Describe the final made field goal in Q4 at 00:09",
            "Brown tip layup",
            "BOS 100, NYK 101",
        ),
        (
            "Who made the Knicks' last field goal of regulation",
            "Brunson pullup jumper",
            "BOS 98, NYK 101",
        ),
        (
            "What was the last made shot of the first overtime",
            "OT 00:01: White fadeaway",
            "BOS 103, NYK 103",
        ),
        ("Who made the final basket in 2OT", "2OT 00:10: Brunson layup", "BOS 103, NYK 105"),
        (
            "Who made the last basket at 00:01 in 1OT",
            "OT 00:01: White fadeaway",
            "BOS 103, NYK 103",
        ),
        (
            "Describe the final made field goal of the fourth quarter "
            "and the score immediately afterward",
            "Brown tip layup",
            "BOS 100, NYK 101",
        ),
    ):
        answer = await _ask(runtime, f"{request} against Boston on January 1, 2026?")
        assert play in answer and score in answer, answer
        assert "REBOUND" not in answer and "Free Throw" not in answer, answer


async def test_clockless_specific_play_prioritizes_the_requested_action_and_player(runtime):
    await _seed(
        runtime,
        [
            (2, "11:01", "made_shot", "NYK", "Brunson layup", 22, 20),
            (2, "10:01", "made_shot", "NYK", "Towns dunk (Brunson assist)", 24, 20),
            (2, "09:01", "missed_shot", "NYK", "MISS Brunson 3PT jumper", 0, 0),
            (2, "08:01", "made_shot", "NYK", "Brunson 3PT jumper (Hart assist)", 27, 20),
            (2, "07:01", "made_shot", "NYK", "Hart 3PT jumper (Brunson assist)", 30, 20),
        ],
    )
    answer = await _ask(
        runtime, "Show me a made three by Jalen Brunson in Q2 against Boston on January 1, 2026."
    )
    assert "Q2 08:01" in answer and "Brunson 3PT jumper" in answer and "BOS 20, NYK 27" in answer, (
        answer
    )
    assert "MISS" not in answer and "Brunson assist" not in answer


async def test_bounded_period_examples_keep_the_requested_action_ahead_of_administration(runtime):
    await _seed(
        runtime,
        [
            (1, "12:00", "period_start", None, "Start period", 0, 0),
            (1, "11:59", "jump_ball", None, "Jump ball", 0, 0),
            (1, "11:43", "made_shot", "BOS", "White dunk", 0, 2),
            (1, "11:32", "timeout", None, "Timeout", 0, 0),
            (1, "11:19", "substitution", "BOS", "White checks out", 0, 0),
            (1, "11:18", "turnover", "NYK", "Brunson bad pass turnover", 0, 0),
        ],
    )
    answer = await _ask(
        runtime,
        "Show me a turnover from the play-by-play in Q1 against Boston on January 1, 2026.",
    )
    assert "Brunson bad pass turnover" in answer and "Q1 11:18" in answer, answer
    assert "Start period" not in answer and "dunk" not in answer, answer


async def test_opponent_and_game_mentions_do_not_set_the_scorer(runtime):
    await _seed(
        runtime,
        [
            (1, "11:49", "made_shot", "NYK", "Brunson 3PT", 3, 0),
            (1, "11:30", "made_shot", "BOS", "White runner", 3, 2),
            (1, "11:10", "made_shot", "BOS", "Brown floater", 3, 4),
            (1, "00:00.6", "made_shot", "NYK", "Towns dunk", 5, 4),
        ],
    )
    for request, play, score in (
        ("Who gave Boston its first lead", "Brown floater", "BOS 4, NYK 3"),
        ("Who scored the last field goal for the Celtics", "Brown floater", "BOS 4, NYK 3"),
        ("Who hit the last basket", "Q1 00:00.6: Towns dunk", "BOS 4, NYK 5"),
        ("When did the lead first change hands", "Brown floater", "BOS 4, NYK 3"),
        ("Who had the opening basket", "Brunson 3PT", "BOS 0, NYK 3"),
    ):
        answer = await _ask(runtime, f"{request} in the Knicks game against BOS on 2026-01-01?")
        assert play in answer and score in answer, answer


async def test_zero_lead_changes_requires_real_scores_not_just_an_empty_timeline(runtime):
    await _seed(
        runtime,
        [
            (1, "11:50", "made_shot", "NYK", "Hart floater", 2, 0),
            (1, "11:30", "made_shot", "BOS", "White layup", 2, 2),
            (1, "11:12", "made_shot", "NYK", "Brunson layup", 4, 2),
            (2, "12:00", "period_start", None, "Start", 0, 0),
        ],
    )
    question = "How many times did the lead change hands against BOS on 2026-01-01 in"
    count = await _ask(runtime, f"{question} Q1?")
    assert "0 lead changes" in count.lower(), count
    missing = await _ask(runtime, f"{question} Q2?")
    assert "0 lead changes" not in missing and "verify" in missing.lower(), missing


async def test_three_as_a_count_does_not_request_a_scoring_event(runtime):
    take = "My three reasons are size, rebounding and spacing."
    await plan(runtime, [text_call(take)])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        answer, _ = await exchange(
            client, token(), "Give me three reasons you trust this roster.", 0
        )
    assert answer == take


async def test_a_reversed_score_is_not_a_made_basket_or_a_new_lead(runtime):
    await _seed(
        runtime,
        [
            (1, "11:41", "made_shot", "BOS", "White jumper", 0, 2),
            (1, "11:38", "made_shot", "NYK", "Brunson 3PT", 3, 2),
            (1, "11:38", "timeout", None, "Review: no basket", 0, 2),
        ],
    )
    for request in ("Who hit the last basket", "Who gave New York its first lead"):
        answer = await _ask(runtime, f"{request} in Q1 against Boston on January 1, 2026?")
        assert "Brunson" not in answer and "verify" in answer.lower(), answer


async def test_new_game_question_does_not_silently_filter_to_the_previous_scorer(runtime):
    await _seed(
        runtime,
        [
            (1, "11:41", "made_shot", "NYK", "Brunson 3PT", 3, 0),
            (1, "11:38", "made_shot", "BOS", "White layup", 3, 2),
        ],
    )
    await plan(runtime, [])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        headers = token()
        answer, revision = await exchange(
            client, headers, "Who gave us our first lead in Q1 against Boston on 2026-01-01?", 0
        )
        assert "Brunson" in answer and "BOS 0, NYK 3" in answer, answer
        answer, _ = await exchange(
            client, headers, "Who hit the last basket of Q1 in that game?", revision
        )
        assert "White layup" in answer and "BOS 2, NYK 3" in answer, answer


async def test_corrections_missing_scores_and_unresolved_games_cannot_supply_a_scorer(runtime):
    await _seed(
        runtime,
        [
            (1, "11:48", "made_shot", "BOS", "White jumper", 0, 2),
            (1, "11:37", "made_shot", "NYK", "Brunson jumper", 2, 1),
            (1, "11:30", "made_shot", "NYK", "Hart tip", 4, 1),
            (4, "00:45", "made_shot", "NYK", "Towns dunk", 99, 98),
            (4, "00:01", "made_shot", "NYK", "Brunson floater", 0, 0),
        ],
    )
    for question in (
        "Who put New York ahead for the first time in Q1 against Boston on January 1, 2026?",
        "Who hit the final basket of Q4 against Boston on January 1, 2026?",
        "Who hit the final basket of Q4 against Boston on January 2, 2026?",
    ):
        answer = await _ask(runtime, question)
        assert not any(name in answer for name in ("Hart", "Brunson", "Towns", "White")), answer
        assert any(
            term in answer.lower() for term in ("verify", "check", "record", "play-by-play")
        ), answer
    for question in (
        "Who made the last basket against Boston?",
        "When did we first take the lead?",
    ):
        answer = await _ask(runtime, question)
        assert "?" in answer and "game" in answer.lower() and "date" in answer.lower(), answer
