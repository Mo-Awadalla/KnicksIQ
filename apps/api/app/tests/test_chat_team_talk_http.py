"""Opinions about this team are specific, checked before a fan sees anything, and never cut off."""

import json

import httpx
import pytest
from app.tests.support.chat_client import packet, plan, runtime, state, text_call, token
from app.tests.support.two_seasons import two_seasons
from app.tests.test_chat_fan_journeys import exchange

__all__ = ["runtime"]

QUESTION = "what do you make of bridges this year"
OPINION = "Bridges has been a letdown, and I'd say it to his face."
REWRITE = "Bridges is at 10.0 points a game, down from 14.0 last season."


def ranking(quote, who):
    claim = {
        "quote": quote,
        "who": who,
        "stat": "points",
        "season": "change",
        "relation": "lowest",
        "than": "everyone",
        "except": [],
    }
    return text_call(json.dumps({"claims": [claim]}))


async def talk(runtime, calls, *questions):
    """Every reply, and what the model was sent. `exchange` checks the stream against the save."""
    await two_seasons(runtime.url)
    await plan(runtime, calls)
    replies, revision = [], 0
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=20
    ) as client:
        headers = token()
        for question in questions or (QUESTION,):
            reply, revision = await exchange(client, headers, question, revision)
            replies.append(reply)
    return replies, (await state(runtime))["requests"]


async def test_the_chat_is_told_both_seasons_and_every_kind_of_record(runtime):
    [reply], [request] = await talk(runtime, [text_call(REWRITE)])
    assert reply == REWRITE
    briefing = request["messages"][0]["content"]
    for fact in (
        "This season (2026-27) the Knicks are 9-11. 1-7 in games decided by five or fewer",
        "Last season they went 15-5. 6-2 in games decided by five or fewer",
        "9-11 at home, 0-0 on the road",
        "Mikal Bridges: this season 25.0% from three on 4.0 threes a game",
        "last season 40.0% from three on 5.0 threes a game",
        "in 20 games, bench, with 5 starts",
    ):
        assert fact in briefing, briefing


@pytest.mark.parametrize(
    "false",
    [
        "Bridges is shooting 44.0% from three.",
        "Bridges is averaging 28.0 points.",  # his minutes, not his scoring
        "Bridges is averaging 10.0 points per 36 minutes.",  # per game, not per 36
        "Bridges' volume is flat (10.0 field goal attempts per game vs. 50.0% last season).",
        "Bridges is at 10.0 field goal attempts a game versus 40.0% from three last year.",
        "Bridges is at 25.0% from three vs 14.0 field goal attempts last year.",
        "Bridges is at 10.0 FGA per game vs. 33.0 last year.",  # prior minutes
        "In 20 games Bridges is at 10.0 FGA per game vs. 50.0% last season.",
        "Hart is getting 8.0 touches per game.",  # points, not tracking
        "Bridges is at 25.0% true shooting.",  # his three-point percentage
        "Bridges has a plus-minus of -1.0.",  # correct magnitude, wrong sign
        "Hart averages 10.0 points and Bridges averages 8.0 points.",  # switched players
        "They're 9-11 on the road.",  # the overall record
        "This is a full season of it now.",
        "Bridges has played 82 games this season.",
        "Bridges averaged 10.0 points last season.",  # current figure
        "Bridges averaged 10.0 points in 2024-25.",  # not a season on the sheet
        "In 2024-25 the Knicks were below .500.",
        "Compare 2026-29 with 2025-26.",  # not a season label
        "Last season the Knicks were below .500.",
        "The Knicks are above .500 on the road.",  # no away games
        "Hart is at 25.0% from three.",
        "This season they're 6-2 in games decided by five or fewer.",
        "They're 8-4 in games decided by five or fewer.",
        "The clutch record flipped (1-7 vs 6-2 last season).",
        "The Knicks went 1-7 in the clutch.",
        "On the road the Knicks went 9-11.",
        "Hart is at 20.0% from three and 50.0% true shooting, versus 20.0% and 50.0% last season.",
        "Hart is at 50.0% true shooting and 20.0% from three, versus 40.0% and 50.0% last season.",
        "Bridges is at 10.0 points a game, up from 14.0 last season.",
        "Bridges scored forty against Boston.",
        "Towns grabbed one rebound.",
        "Hart's minutes are getting squeezed.",
        "Shamet is giving them 12.0 points off the bench.",
        "Bridges is the one guy who fell off.",
        "The drop is specific to those two.",
        'Bridges said, "trade me".',
        "They win 45.0% of their games.",
    ],
)
async def test_a_false_sentence_is_rewritten_before_anything_is_shown(runtime, false):
    [reply], requests = await talk(runtime, [text_call(f"{OPINION} {false}"), text_call(REWRITE)])
    assert reply == REWRITE
    assert len(requests) == 2


async def test_same_numbers_are_valid_for_the_right_metrics_and_players(runtime):
    draft = (
        "Bridges is at 25.0% from three in 28.0 minutes a game. "
        "Hart averages 8.0 points and Bridges averages 10.0 points."
    )
    [reply], _ = await talk(runtime, [text_call(draft)])
    assert reply == draft


@pytest.mark.parametrize(
    "draft",
    [
        "Hart is at 50.0% true shooting and 20.0% from three, versus 50.0% and 40.0% last season.",
        "Hart is at 20.0% from three and 50.0% true shooting, versus 40.0% and 50.0% last season.",
        "Hart is at 50.0% true shooting and 20.0% from three, "
        "versus 40.0% from three and 50.0% true shooting last season.",
        "We're 1-7 in close games, after going 6-2 last season.",
        "Bridges takes 10.0 field goal attempts per game vs. 14.0 last season.",
        "Bridges is at 25.0% from three on 4.0 attempts a game vs. 40.0% on 5.0 last year.",
        "Bridges takes 10.0 field goal attempts a game. His true shooting is 50.0%.",
        "Bridges is at 10.0 FGA vs. 14.0 last season, in 20 games.",
        "Bridges is at 25.0% from three on 4.0 attempts, down from 40.0% last season.",
        "Brunson has 2.0 assists against 0.0 turnovers, and last year it was 2.0 against 0.0.",
    ],
)
async def test_joined_rates_and_explicit_scopes_are_preserved(runtime, draft):
    [reply], _ = await talk(runtime, [text_call(draft)])
    assert reply == draft


async def test_partial_season_can_be_described_but_not_called_complete(runtime):
    draft = "It's not a full season yet. We've played 20 games."
    [reply], _ = await talk(runtime, [text_call(draft)], "Are we contenders?")
    assert reply == draft


async def test_current_standing_uses_the_published_record_without_an_extra_lookup(runtime):
    draft = "The Knicks are below .500."
    [reply], _ = await talk(runtime, [text_call(draft)])
    assert reply == draft


async def test_opponent_points_and_last_seasons_standing_use_the_right_split(runtime):
    draft = (
        "Last season the Knicks were above .500. This season they allowed 110.0 points per game."
    )
    [reply], _ = await talk(runtime, [text_call(draft)])
    assert reply == draft


async def test_a_wrong_ranking_is_corrected_with_the_real_numbers(runtime):
    draft = "Bridges has dropped the hardest in scoring."
    [reply], requests = await talk(
        runtime, [text_call(draft), ranking(draft, "Mikal Bridges"), text_call(REWRITE)]
    )
    assert reply == REWRITE
    note = requests[2]["messages"][-1]["content"]
    assert "Josh Hart is lower than Mikal Bridges" in note and "-5 against -4" in note


async def test_a_true_ranking_is_shown(runtime):
    draft = "Hart has dropped the hardest in scoring."
    [reply], _ = await talk(runtime, [text_call(draft), ranking(draft, "Josh Hart")])
    assert reply == draft


async def test_a_reply_that_never_comes_right_loses_only_its_bad_sentence(runtime):
    draft = text_call(f"{OPINION} Bridges is shooting 44.0% from three.")
    [reply], requests = await talk(runtime, [draft, draft, text_call(REWRITE)])
    assert reply == OPINION
    assert len(requests) <= 2


@pytest.mark.parametrize("standalone", [True, False])
async def test_an_inline_reference_does_not_splice_a_box_score_into_a_take(runtime, standalone):
    lookup = {
        "index": 0,
        "id": "lookup",
        "type": "function",
        "function": {
            "name": "lookup",
            "arguments": json.dumps({"question": "What is Hart averaging in points this season?"}),
        },
    }
    call = {
        "steps": [
            {"data": packet(tool_calls=[lookup])},
            {"data": packet(finish="tool_calls")},
            {"data": "[DONE]"},
        ]
    }
    take = "Hart is at 20.0% from three this season"
    draft = "[[f1]]" if standalone else take + " [[f1]]."
    [reply], _ = await talk(runtime, [call, text_call(draft)], "How worried are you about Hart?")
    if standalone:
        assert "Hart" in reply and "8.0 points" in reply, reply
    else:
        assert reply == take + ".", reply


async def test_an_unoffered_lookup_cannot_extend_a_rewrite(runtime):
    call = {
        "index": 0,
        "id": "bad",
        "type": "function",
        "function": {"name": "lookup", "arguments": '{"question":"Who scored?"}'},
    }
    extra = {
        "steps": [
            {"data": packet(tool_calls=[call])},
            {"data": packet(finish="tool_calls")},
            {"data": "[DONE]"},
        ]
    }
    draft = text_call(f"{OPINION} Bridges is shooting 44.0% from three.")
    [reply], requests = await talk(runtime, [draft, extra, text_call(REWRITE)])
    assert reply == OPINION
    assert len(requests) <= 2


async def test_a_failed_rewrite_still_shows_the_checked_part(runtime):
    [reply], _ = await talk(
        runtime, [text_call(f"{OPINION} Bridges is shooting 44.0% from three.")]
    )
    assert reply == OPINION


async def test_a_draft_the_model_did_not_finish_is_not_shown(runtime):
    unfinished = {
        "steps": [
            {"data": packet(f"{OPINION} What worries me is")},
            {"data": packet(finish="length")},
            {"data": "[DONE]"},
        ]
    }
    [reply], _ = await talk(runtime, [unfinished, text_call(REWRITE)])
    assert reply == REWRITE


@pytest.mark.parametrize(
    "question",
    [
        "are we contenders this season",
        "is this team better than last year's",
        "is brunson playing too many minutes",
        "who looks washed",
        "i'm losing faith man",
        "og or bridges",
        "convince me not to give up",
    ],
)
async def test_fan_opinions_get_this_teams_numbers(runtime, question):
    [reply], [request] = await talk(runtime, [text_call(OPINION)], question)
    assert reply == OPINION
    assert "the Knicks are 9-11" in request["messages"][0]["content"]


async def test_mentioning_last_year_does_not_swap_the_season(runtime):
    replies, requests = await talk(
        runtime,
        [text_call(REWRITE), text_call(OPINION)],
        QUESTION,
        "he was better last year right",
    )
    assert replies == [REWRITE, OPINION]
    assert "This season (2026-27) the Knicks are 9-11" in requests[1]["messages"][0]["content"]


async def test_role_followup_keeps_the_fans_subject_not_the_other_player_in_the_reply(runtime):
    first = "Shamet averages 12.0 points. Bridges is at 10.0."
    wrong = "Shamet is averaging 12.0 points off the bench."
    replies, requests = await talk(
        runtime,
        [text_call(first), text_call(wrong), text_call(wrong)],
        "Is Shamet carrying the bench?",
        "Is that as a reserve?",
    )
    assert replies[0] == first
    assert "Shamet" in replies[1] and "5 starts" in replies[1] and "15" in replies[1]
    assert "Bridges" not in replies[1] and "12.0 points off the bench" not in replies[1]
    assert len(requests) == 1  # The scope is already known.


async def test_trimming_an_incorrect_ranking_cannot_change_the_subject(runtime):
    claim = "Shamet has dropped the hardest in scoring."
    draft = f"{claim} Bridges is at 10.0 points this season."
    replies, _ = await talk(
        runtime,
        [text_call(draft), ranking(claim, "Landry Shamet")] * 2,
        "Is Shamet carrying the bench?",
        "Is that as a reserve?",
    )
    assert "Shamet" in replies[0] and "12.0 points" in replies[0], replies
    assert "Shamet" in replies[1] and "5 starts" in replies[1] and "15" in replies[1], replies
    assert all("Bridges" not in reply for reply in replies)


async def test_rate_comparison_keeps_its_unit_on_the_second_number(runtime):
    line = "Bridges is at 12.9 points per 36 minutes, down from 15.3 last season."
    [answer], _ = await talk(
        runtime, [text_call(line)], "How do you feel about Bridges' scoring per 36?"
    )
    assert answer == line


async def test_two_unfounded_diagnoses_leave_a_comparison_and_its_limits(runtime):
    [answer], _ = await talk(
        runtime,
        [text_call("His role has changed."), text_call("He's missing clean looks.")],
        "Has Mikal just lost it or is it the way we use him?",
    )
    assert all(v in answer for v in ("Bridges", "10.0", "14.0", "25.0%", "40.0%")), answer
    assert "last season" in answer.lower() and "role" in answer.lower(), answer
    assert "role has changed" not in answer and "clean looks" not in answer


async def test_started_and_reserve_counts_are_checked_separately(runtime):
    wrong = "Shamet made 15 starts."
    right = "Shamet made 5 starts and came off the bench 15 times."
    replies, _ = await talk(
        runtime, [text_call(wrong), text_call(right)], "What do you make of Shamet?"
    )
    assert replies == [right]


async def test_a_stat_question_after_an_opinion_is_about_the_same_player(runtime):
    replies, requests = await talk(
        runtime, [text_call(OPINION)], QUESTION, "how many total points did he score this season?"
    )
    assert "Bridges" in replies[1] and "200" in replies[1]
    assert len(requests) == 1


@pytest.mark.parametrize(
    "garbled",
    [
        "## KnicksIQ\n\nBridges has been a letdown.",
        "The user wants me to rewrite my previous reply. Bridges has been a letdown.",
        "<ds_safety>[\u5206\u7c7b]\u65e0</ds_safety>Safe",
        "I'll keep the draft to two numbers. Bridges has been a letdown.",
    ],
)
async def test_a_reply_a_model_host_garbled_is_never_shown(runtime, garbled):
    [reply], requests = await talk(runtime, [text_call(garbled), text_call(REWRITE)])
    assert reply == REWRITE
    # Asked again from scratch, so the garbled text can't steer the next reply.
    assert requests[1]["messages"] == requests[0]["messages"]
