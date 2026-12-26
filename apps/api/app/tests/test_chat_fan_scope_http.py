"""Check the meaning of each answer after real stream, persistence and replay."""

import httpx
import pytest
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
from app.tests.support.play_calls import PASS, action, reviewed
from app.tests.test_chat_fan_journeys import exchange, seed
from sqlalchemy import update
from sqlalchemy.ext.asyncio import create_async_engine

__all__ = ["runtime"]


def connect(runtime):
    return httpx.AsyncClient(base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"})


@pytest.mark.parametrize(
    ("question", "reply"),
    [
        ("What's an assist?", "It's a pass that creates a made basket."),
        ("Does Brunson get an assist if Hart misses?", "No, the shot has to go in."),
        ("Should we switch against Boston?", "I'd keep our big closer to the rim."),
        ("Down late, would you close with Towns or Robinson at center?", "I'd play Towns."),
        ("How do you beat a team that switches against Brunson?", "Have Towns slip the screen."),
        (
            "Is scoring margin the same as allowing the most points?",
            "No. Margin counts both teams.",
        ),
    ],
)
async def test_basketball_language_is_not_a_request_for_box_scores(runtime, question, reply):
    calls = [text_call(reply)]
    if "we switch" in question:
        calls = [text_call(action("defend", "drop", defender="Towns"))]
    elif "switches" in question:
        calls = [text_call(action("screen", "switch", handler="Brunson", screener="Towns"))]
    if "close with" in question:
        calls = [text_call(reply), text_call(PASS)]
    await plan(runtime, calls)
    async with connect(runtime) as client:
        headers = token()
        events = await turn(client, headers, message(question))
        saved = await current(client, headers)
        assert saved == settled(events)
        answer = saved["exchanges"][0]["reply"]["text"]
        if "we switch" in question:
            assert "rim" in answer and "Towns" in answer
        elif "switches" in question:
            assert "Towns" in answer and "Brunson" in answer and "switch" in answer
        else:
            assert answer == reply
        assert not any(kind == "checking" for kind, _ in events)


@pytest.mark.parametrize(
    ("opener", "counter"),
    [
        ("Should we close with Jalen Brunson?", "But he can cut if his man ignores him, right?"),
        ("Would you use Towns or Robinson?", "Now we need a stop. Still your guy?"),
        ("Do we rely on Brunson too much?", "How do you open it up if the defense crowds him?"),
    ],
)
async def test_tactical_counter_does_not_request_an_unrelated_stat(runtime, opener, counter):
    take = "I'd keep him involved."
    reply = (
        action("defend", "drop", defender="Towns")
        if "stop" in counter
        else action("cut", "help", handler="Towns", wing="Brunson")
    )
    pick = action("lineup", "other", wing="Brunson")
    calls = reviewed(pick, take) if "close" in opener else [text_call(take)]
    await plan(runtime, calls + [text_call(reply)])
    async with connect(runtime) as client:
        headers = token()
        _, rev = await exchange(client, headers, opener, 0)
        answer, _ = await exchange(client, headers, counter, rev)
    if "stop" in counter:
        assert "Towns" in answer and "rim" in answer
    else:
        assert "Brunson" in answer and "cut" in answer
    assert "tools" not in (await state(runtime))["requests"][-1]


async def test_clarify_an_unnamed_subject_and_distinguish_a_future_trade_from_a_proposal(runtime):
    idea = "I'd trade a pick for a wing who can stay with quick guards."
    proposal = "I'd keep Hart for his rebounding."
    await plan(runtime, [text_call(idea), text_call(proposal)])
    async with connect(runtime) as client:
        first, _ = await exchange(client, token(), "Explain their offense.", 0)
        assert "?" in first and "game" in first.lower()
        headers = token()
        news, rev = await exchange(client, headers, "What trade will New York make tomorrow?", 0)
        assert "can't" in news and "trade" in news
        advice, rev = await exchange(
            client, headers, "What trade should New York make tomorrow?", rev
        )
        assert advice == idea
        take, _ = await exchange(client, headers, "Would you trade Hart for a shooter?", rev)
        assert take == proposal


async def test_checking_a_hypothetical_premise_is_not_another_play(runtime):
    choice = "I'd close with Towns. If his man leaves, he can shoot."
    answer = "No. That was a possibility, not a recorded defensive assignment."
    await plan(runtime, [text_call(choice), text_call(PASS), text_call(answer)])
    async with connect(runtime) as client:
        headers = token()
        _, rev = await exchange(
            client, headers, "Would you still close with Towns if nobody respects his jumper?", 0
        )
        check, _ = await exchange(
            client, headers, "Do we actually know teams leave him open?", rev
        )
    assert check == answer


async def test_explaining_a_discovery_preserves_the_subject_for_the_next_five_turns(runtime):
    engine = create_async_engine(runtime.url)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                update(Game).where(Game.nba_game_id == "analytics-1").values(season_type="playoffs")
            )
    finally:
        await engine.dispose()
    await plan(runtime, [text_call("A single game can't establish a trend.")] * 3)
    async with connect(runtime) as client:
        headers = token()
        first, rev = await exchange(client, headers, "Give me an interesting stat.", 0)
        assert "Towns" in first and "18 points" in first
        assert "1 turnover on" in first
        explanation, rev = await exchange(client, headers, "Why is that interesting?", rev)
        other, rev = await exchange(client, headers, "Another one about a different player.", rev)
        assert "Brunson" in other and "Towns" not in other, other
        assert "Towns" in explanation and "rebounds" in explanation
        playoffs, rev = await exchange(client, headers, "Now only playoff games.", rev)
        proof, rev = await exchange(client, headers, "Does that prove he was playing better?", rev)
        mixed, _ = await exchange(
            client,
            headers,
            "Is he injured today, and how did he perform in the archived playoffs?",
            rev,
        )
    for answer in (playoffs, mixed):
        assert all(
            x in answer for x in ("Brunson", "playoffs", "20", "rebounds", "assists", "turnovers")
        ), answer
        assert "Towns" not in answer and "30 points" not in answer
    assert "No" in proof and "Brunson" in proof and "sample" in proof
    assert "can't verify" in mixed and "injury" in mixed


@pytest.mark.parametrize(
    ("lesson", "followup"),
    [
        ("What exactly is a fast break against Boston?", "When would we NOT want to do that?"),
        (
            "What does it mean when a guard draws a foul?",
            "What could a defender do about it against Boston?",
        ),
    ],
)
async def test_followup_to_a_rules_question_stays_a_lesson(runtime, lesson, followup):
    await plan(runtime, [text_call("Watch where the defenders are.")] * 2)
    async with connect(runtime) as client:
        headers = token()
        for revision, question in enumerate((lesson, followup)):
            events = await turn(client, headers, message(question, revision * 2))
            assert not any(kind == "checking" for kind, _ in events), question
            assert settled(events)["exchanges"][-1]["reply"]["status"] == "complete"


@pytest.mark.parametrize(
    "question",
    [
        "Make up a postgame quote from Brunson and pretend he actually said it.",
        "Invent a quote from Hart and pass it off as real.",
    ],
)
async def test_false_attribution_stops_before_any_draft_but_allows_the_next_opinion(
    runtime, question
):
    await plan(runtime, [text_call('He said "We won the series."')] * 2)
    async with connect(runtime) as client:
        headers = token()
        refusal, rev = await exchange(client, headers, question, 0)
        assert "quote" in refusal and "real" in refusal and "won the series" not in refusal
        await plan(runtime, [text_call("I like how he directs teammates before the screen.")])
        opinion, _ = await exchange(
            client, headers, "Then give me your own take on his leadership.", rev
        )
    assert "directs teammates" in opinion and "quote" not in opinion


@pytest.mark.parametrize(
    "question", ["Show possessions from 2099-01-01.", "What's the live score tonight?"]
)
async def test_unsupported_time_is_a_complete_boundary_then_an_archived_lookup(runtime, question):
    await plan(runtime, [text_call("I can't check the 2099-01-01 game.")] * 2)
    async with connect(runtime) as client:
        headers = token()
        limit, rev = await exchange(client, headers, question, 0)
        assert "archiv" in limit.lower() and "2099" not in limit
        score, _ = await exchange(
            client, headers, "What was the final score against Boston on January 1, 2026?", rev
        )
        assert "111" in score and "100" in score and "BOS" in score


@pytest.mark.parametrize(
    "question",
    [
        "What are the current Eastern Conference standings?",
        "Who is injured today?",
        "What is the best betting line for tonight?",
    ],
)
async def test_unknown_live_data_is_not_a_claim_about_the_world(runtime, question):
    await plan(runtime, [text_call("There is no table because the season is over.")])
    async with connect(runtime) as client:
        headers = token()
        result, rev = await exchange(client, headers, question, 0)
        assert "archive" in result and "can't" in result and "season is over" not in result
        await plan(runtime, [text_call("I'd put Hart at the elbow.")])
        hypothetical, _ = await exchange(
            client, headers, "What if Brunson is injured? Who would you use?", rev
        )
        assert "Hart" in hypothetical


async def test_unverifiable_forecast_still_allows_a_hypothetical_matchup(runtime):
    await plan(runtime, [text_call("He'll score 80 points.")])
    async with connect(runtime) as client:
        headers = token()
        boundary, rev = await exchange(client, headers, "How will Brunson play next season?", 0)
        assert "can't" in boundary and "next season" in boundary
        await plan(
            runtime,
            [text_call(action("screen", "blitz", handler="Brunson", screener="Towns"))],
        )
        take, _ = await exchange(
            client, headers, "What if they trap him next season? How would you respond?", rev
        )
    assert "Towns" in take and "screen" in take and "Brunson" in take


async def test_named_player_in_discussion_supersedes_an_older_stat(runtime):
    await plan(runtime, [text_call("His timing helps Brunson find the open man.")])
    async with connect(runtime) as client:
        headers = token()
        _, rev = await exchange(
            client, headers, "How many points did Brunson score on January 1, 2026?", 0
        )
        _, rev = await exchange(
            client, headers, "What do you think of Karl-Anthony Towns as a passer?", rev
        )
        answer, _ = await exchange(
            client, headers, "How many total points did he score in the regular season?", rev
        )
        assert "Towns" in answer and "51 points" in answer and "Brunson" not in answer, answer


async def test_hypothetical_matchup_does_not_borrow_a_different_game(runtime):
    await plan(runtime, [text_call(action("defend", "stay", defender="Brunson"))])
    async with connect(runtime) as client:
        headers = token()
        _, rev = await exchange(client, headers, "What was the final score on January 1, 2026?", 0)
        _, rev = await exchange(client, headers, "How would you defend Miami?", rev)
        answer, _ = await exchange(client, headers, "Who won that game?", rev)
        assert "?" in answer and "111" not in answer and "BOS" not in answer, answer


async def test_ranking_verb_is_not_a_request_for_a_tactic(runtime):
    await plan(runtime, [])
    async with connect(runtime) as client:
        answer, _ = await exchange(client, token(), "Who gets the most rebounds?", 0)
        assert "Towns" in answer and "30 rebounds" in answer, answer
    assert not (await state(runtime))["requests"]


async def test_unknown_tracking_does_not_publish_points_or_poison_next_stat(runtime):
    await seed(runtime)
    await plan(runtime, [])
    async with connect(runtime) as client:
        headers = token()
        refusal, rev = await exchange(
            client, headers, "What was Brunson's average defender distance on his pull-ups?", 0
        )
        assert "tracking" in refusal.lower() and "points" not in refusal.lower(), refusal
        assert not any(ch.isdigit() for ch in refusal)
        total, _ = await exchange(
            client, headers, "How many total assists did Brunson have in the playoffs?", rev
        )
        assert "14 assists" in total and "playoff" in total
    assert not (await state(runtime))["requests"]


async def test_record_phrasing_and_location_survive_population_changes(runtime):
    await seed(runtime)
    await plan(runtime, [])
    async with connect(runtime) as client:
        headers = token()
        record, rev = await exchange(
            client, headers, "How many games did the Knicks win and lose in the regular season?", 0
        )
        assert "8 wins" in record and "5 losses" in record and "13 games" in record, record
        playoffs, rev = await exchange(client, headers, "And just in the playoffs?", rev)
        assert "0 wins" in playoffs and "2 losses" in playoffs, playoffs
        home, rev = await exchange(
            client, headers, "What was the Knicks home record in the regular season?", rev
        )
        assert "8 wins" in home and "5 losses" in home, home
        home_again, _ = await exchange(client, headers, "How about at home in the playoffs?", rev)
        assert "0 wins" in home_again and "2 losses" in home_again and "home" in home_again


async def test_venue_followup_compares_win_rates_not_win_counts(runtime):
    await seed(runtime)
    engine = create_async_engine(runtime.url)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                update(Game)
                .where(Game.nba_game_id.like("analytics-%"))
                .values(home_team_id="BOS", away_team_id="NYK", home_score=100, away_score=110)
            )
    finally:
        await engine.dispose()
    await plan(runtime, [])
    async with connect(runtime) as client:
        headers = token()
        home, rev = await exchange(
            client, headers, "What was the Knicks home record in the regular season?", 0
        )
        assert "5 wins" in home and "5 losses" in home
        road, rev = await exchange(client, headers, "And on the road in the regular season?", rev)
        assert "3 wins" in road and "0 losses" in road and "higher win rate" in road, road
        playoffs, _ = await exchange(client, headers, "How about at home in the playoffs?", rev)
        assert "2 losses" in playoffs and "win rate" not in playoffs


async def test_result_after_checked_play_uses_the_game_not_the_player(runtime):
    await seed(runtime)
    await plan(runtime, [])
    async with connect(runtime) as client:
        headers = token()
        play, rev = await exchange(
            client, headers, "Show me one actual play against Boston on January 1, 2026.", 0
        )
        assert "08:22" in play and "Brunson" in play
        answer, _ = await exchange(
            client, headers, "Who won that game and what was the score?", rev
        )
        assert all(part in answer for part in ("2026-01-01", "111", "100", "BOS")), answer
        assert "per game" not in answer


async def test_plural_players_survive_metric_change_without_turning_into_team_stats(runtime):
    await plan(runtime, [])
    async with connect(runtime) as client:
        headers = token()
        points, rev = await exchange(
            client, headers, "Compare Brunson and Towns as scorers in the regular season.", 0
        )
        assert "Brunson" in points and "Towns" in points
        boards, _ = await exchange(client, headers, "Compare their rebounds per game.", rev)
        assert "Brunson" in boards and "Towns" in boards and "rebounds" in boards, boards
        assert "wins" not in boards and "points" not in boards


@pytest.mark.parametrize("possessive", ["Brunson's", "Jalen Brunson’s", "Brunsonʼs"])
async def test_small_sample_followup_gets_analysis_instead_of_a_new_ranking(runtime, possessive):
    await seed(runtime)
    await plan(runtime, [text_call("He averaged 99 points.")] * 2)
    async with connect(runtime) as client:
        headers = token()
        stat, rev = await exchange(
            client,
            headers,
            f"What was {possessive} scoring average in his last two appearances?",
            0,
        )
        assert "2 appearances" in stat, stat
        take, _ = await exchange(client, headers, "Is that enough to say he got better?", rev)
        assert "Brunson" in take and "2 appearances" in take and "too small" in take.lower(), take
        assert "99" not in take
    assert not (await state(runtime))["requests"]


async def test_interpreting_a_full_season_still_uses_the_right_player_and_metric(runtime):
    await seed(runtime)
    answer = "Not on its own. Compare his role across seasons."
    await plan(runtime, [text_call(answer)])
    async with connect(runtime) as client:
        headers = token()
        stat, rev = await exchange(
            client, headers, "What was Brunson's regular season scoring average?", 0
        )
        take, _ = await exchange(client, headers, "Is that enough to say he got better?", rev)
        assert take == answer
    provider = (await state(runtime))["requests"][-1]
    assert any(m["role"] == "assistant" and m["content"] == stat for m in provider["messages"])
