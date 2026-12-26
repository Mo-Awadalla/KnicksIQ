"""A checked observation is not necessarily the answer the fan requested."""

import httpx
import pytest
from app.tests.support.chat_client import plan, runtime, state, text_call, token
from app.tests.support.two_seasons import two_seasons
from app.tests.test_chat_fan_journeys import exchange
from app.tests.test_chat_measure_set_http import seed_measure_sets

__all__ = ["runtime"]

SCORERS = "What are Hart, Brunson and Bridges averaging in points per game this season?"


async def conversation(runtime, *messages, calls=()):
    await plan(runtime, list(calls))
    replies = []
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=20
    ) as client:
        headers, revision = token(), 0
        for question in messages:
            reply, revision = await exchange(client, headers, question, revision)
            replies.append(reply)
    return replies


async def test_ordinal_is_a_selection_not_another_list_or_team_average(runtime):
    await two_seasons(runtime.url)
    first, second = await conversation(runtime, SCORERS, "Who is second among those three?")
    assert all(name in first for name in ("Brunson", "Hart", "Bridges"))
    assert "Bridges" in second.split(".")[0] and "10.0" in second, second
    assert "Knicks averaged" not in second


async def test_an_ordinal_followup_can_select_the_last_person_in_a_ranking(runtime):
    await two_seasons(runtime.url)
    _, reply = await conversation(
        runtime,
        "Order Brunson, Hart and Bridges by points per game from highest to lowest this season.",
        "And which of them is third?",
    )
    assert "Hart was third" in reply and "8.0" in reply, reply
    _, ascending = await conversation(
        runtime,
        "Rank Hart, Shamet, Brunson and Bridges by points per game, lowest to highest.",
        "And which of them is third?",
    )
    assert "Shamet was third" in ascending and "12.0" in ascending, ascending


async def test_two_player_gap_reuses_the_measure_not_an_unfiltered_team_summary(runtime):
    await two_seasons(runtime.url)
    _, gap = await conversation(
        runtime, "Give me Brunson and Hart's points per game this season.", "What's the gap?"
    )
    assert "18" in gap and "Brunson" in gap and "Hart" in gap, gap
    _, difference = await conversation(
        runtime,
        "Who has more total rebounds this season, Bridges or Hart?",
        "How big is the gap?",
    )
    assert "60 rebounds" in difference and "Hart" in difference, difference


async def test_monthly_request_cannot_be_answered_with_a_season_average(runtime):
    await two_seasons(runtime.url)
    [answer] = await conversation(
        runtime, "What are Josh Hart's three-point percentages by month this season?"
    )
    assert "2026-10" in answer and "2026-11" in answer, answer
    assert "20.0%" in answer and "5 appearances" in answer and "15 appearances" in answer, answer
    [ambiguous] = await conversation(runtime, "Josh Hart shooting percentages by month this season")
    assert "?" in ambiguous and "percentage" in ambiguous, ambiguous
    assert "points per game" not in ambiguous, ambiguous


async def test_split_followup_does_not_lose_the_player_or_the_groups(runtime):
    await seed_measure_sets(runtime.url)
    _, answer = await conversation(
        runtime,
        "Compare Brunson's points per game at home and away in the regular season.",
        "Which is higher and by how much?",
    )
    assert "Brunson" in answer and "10" in answer and "away" in answer.lower(), answer
    assert "wins" not in answer and "losses" not in answer


async def test_a_change_followup_reuses_both_players_and_both_seasons(runtime):
    await two_seasons(runtime.url)
    _, answer = await conversation(
        runtime,
        "Compare Hart and Bridges' three-point percentages this season vs last season.",
        "Which of them fell further?",
    )
    assert "Hart" in answer.split(".")[0] and "20" in answer, answer


async def test_previous_season_shooting_is_not_a_request_for_scoring_totals(runtime):
    await two_seasons(runtime.url)
    old, change = await conversation(
        runtime,
        "What was Hart's three point percentage last season?",
        "How many percentage points lower is it this season?",
    )
    assert "40.0%" in old
    assert "Hart" in change and "20" in change and "percentage points" in change, change
    assert "total points" not in change


async def test_an_interpretation_chooses_an_operation_not_the_result(runtime):
    await two_seasons(runtime.url)
    _, answer = await conversation(
        runtime, SCORERS, "Who gets the silver medal here?", calls=[text_call('"second"')]
    )
    assert "Bridges" in answer and "10.0" in answer, answer
    assert len((await state(runtime))["requests"]) == 1


@pytest.mark.parametrize("bad", ['{"second":"Hart","points":999}', '"second" trailing text'])
async def test_model_cannot_write_the_result_of_a_stat_selection(runtime, bad):
    await two_seasons(runtime.url)
    _, answer = await conversation(
        runtime, SCORERS, "Who gets the silver medal here?", calls=[text_call(bad)]
    )
    assert "?" in answer and "999" not in answer and "Hart" not in answer, answer


async def test_a_direct_shooting_query_is_not_repeated_as_an_opinion(runtime):
    await two_seasons(runtime.url)
    [answer] = await conversation(
        runtime, "What are Shamet and Hart shooting from three this season?"
    )
    assert "40.0%" in answer and "20.0%" in answer and "Bridges" not in answer, answer
    assert not (await state(runtime))["requests"]


async def test_a_change_followup_can_benchmark_both_players(runtime):
    await two_seasons(runtime.url)
    _, answer = await conversation(
        runtime,
        "Did Hart's three point percentage fall more than Bridges'?",
        "How does that compare to league average?",
    )
    assert "Hart" in answer and "Bridges" in answer and "league" in answer, answer
    assert "can't verify" in answer and "wins" not in answer, answer


async def test_ordinary_opinion_is_not_mistaken_for_a_statistic(runtime):
    await two_seasons(runtime.url)
    take = "We're 9-11, but I like our chances if the wings can give Brunson some room."
    [answer] = await conversation(
        runtime, "Sell me on this team, I think they're just average.", calls=[text_call(take)]
    )
    assert answer == take


async def test_playing_less_is_a_judgment_until_a_measure_is_requested(runtime):
    await two_seasons(runtime.url)
    first = "I'd look at his minutes and his shot separately."
    follow = "Bridges is at 12.9 points per 36 minutes. I'd still worry about his shot."
    assert await conversation(
        runtime,
        "Has Mikal actually gotten worse or is he just playing less?",
        "Would comparing his scoring per 36 change your mind?",
        calls=[text_call(first), text_call(follow)],
    ) == [first, follow]


async def test_venue_aliases_keep_order_and_scoring_unit(runtime):
    await seed_measure_sets(runtime.url)
    for wording, expected in (
        ("at the Garden than on the road", "No"),
        ("on the road than at MSG", "Yes"),
    ):
        [answer] = await conversation(runtime, f"Does Brunson give us more scoring {wording}?")
        assert answer.startswith(expected) and "10.0 points per game" in answer, answer
        assert "20.0 points per game" in answer and "30.0 points per game" in answer


async def test_recent_offense_uses_matching_windows_not_just_the_wins(runtime):
    await two_seasons(runtime.url)
    recent, again = await conversation(
        runtime,
        "Has the offense been better the last five games or do I just remember the wins?",
        "Compare what we averaged in those five with the five right before them.",
    )
    for answer in (recent, again):
        assert "99.8 points per game" in answer and "107.0 points per game" in answer, answer
        assert "lower" in answer, answer


async def test_spelled_and_numeric_windows_use_the_same_season_baseline(runtime):
    await two_seasons(runtime.url)
    for count in ("five", "5"):
        [answer] = await conversation(
            runtime, f"Compare Knicks points per game in the last {count} games vs this season."
        )
        assert "99.8" in answer and "111.5" in answer, answer


async def test_touches_are_not_a_scoring_average(runtime):
    await two_seasons(runtime.url)
    [answer] = await conversation(runtime, "Compare Hart's touches per game this season vs last.")
    assert "tracking" in answer and "points" not in answer


async def test_an_opponent_scoped_average_is_not_a_single_game(runtime):
    await seed_measure_sets(runtime.url)
    [answer] = await conversation(
        runtime, "How many points per game did Brunson average against Boston this season?"
    )
    assert "20.0 points per game" in answer and "BOS" in answer, answer


@pytest.mark.parametrize("minimum", ["20+", "20 points or more"])
async def test_scored_minimum_is_not_a_single_game_identifier(runtime, minimum):
    await seed_measure_sets(runtime.url)
    [answer] = await conversation(
        runtime, f"What was the Knicks' regular season record when Brunson scored {minimum}?"
    )
    assert "1 win and 1 loss" in answer or "1-1" in answer, answer


async def test_an_unavailable_denominator_does_not_fall_back_to_an_appearance(runtime):
    await two_seasons(runtime.url)
    [answer] = await conversation(
        runtime, "How many rebounds per 100 possessions does Josh Hart average this season?"
    )
    assert "possession" in answer.lower() and "7.0" not in answer and "per game" not in answer
