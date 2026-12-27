"""A basketball proposal is not news. The fan sees only the checked, saved reply."""

import httpx
import pytest
from app.tests.support.chat_client import plan, runtime, state, text_call, token
from app.tests.support.play_calls import FAIL, PASS
from app.tests.test_chat_fan_journeys import exchange
from app.tests.test_chat_measure_set_http import seed_measure_sets
from app.tests.test_chat_team_talk_http import talk

__all__ = ["runtime"]

IDEA = (
    "If Alex Caruso were available, I'd offer Hart for him. "
    "I'd want a guard who can fight over screens, even if it costs us on the glass."
)


async def test_trade_advice_can_name_a_target_but_cannot_claim_availability(runtime):
    replies, requests = await talk(
        runtime,
        [text_call("Caruso is available for a pick."), text_call(IDEA)],
        "Pitch me a Knicks trade right now. Who would you give up and for whom?",
        "Is he actually available?",
    )
    assert replies[0] == IDEA
    assert "can't" in replies[1] and "available" in replies[1]
    assert len(requests) == 2


@pytest.mark.parametrize(
    "unsupported",
    [
        "Hart's on the trade block.",
        "Realistically he's untouchable.",
        "Caruso is a more gettable target.",
        "The Knicks are shopping Hart.",
        "The asking price is Hart and a pick.",
        "They want a first-round pick for him.",
        "The salaries match, so the deal works.",
        "Bridges is the salary match and the defensive wing going out.",
        "The trade works under the cap.",
        "I'd offer Hart because Caruso is available.",
        "If I were GM, I'd move Hart since he has an expiring contract.",
        "New York signed Caruso yesterday.",
    ],
)
async def test_market_claims_are_rewritten_not_published_as_trade_advice(runtime, unsupported):
    [reply], requests = await talk(
        runtime,
        [text_call(unsupported), text_call(IDEA)],
        "What's your trade idea for the Knicks?",
    )
    assert reply == IDEA
    assert len(requests) == 2


async def test_hypothetical_acquisition_is_not_a_player_already_on_the_team(runtime):
    replies, _ = await talk(
        runtime,
        [text_call("I'd go after Mikal Bridges. He fits next to Brunson."), text_call(IDEA)],
        "If I could trade for any non-Knick to help Brunson, who would you want and why?",
    )
    assert replies == [IDEA]


async def test_trade_news_and_conditional_proposals_have_different_answers(runtime):
    proposed = "If the salaries match, I'd trade a pick for a wing who can chase shooters."
    await plan(runtime, [text_call(proposed)])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        headers = token()
        news, revision = await exchange(client, headers, "Who's on the trade block?", 0)
        assert "can't" in news and "trade" in news
        answer, _ = await exchange(
            client, headers, "What trade would you suggest instead?", revision
        )
        assert answer == proposed
    assert len((await state(runtime))["requests"]) == 1


async def test_asking_if_someone_is_available_is_not_a_what_if(runtime):
    await plan(runtime, [text_call(IDEA)])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        news, _ = await exchange(
            client, token(), "Do you know if Hart is available for a trade?", 0
        )
        assert "can't" in news and "available" in news
    assert not (await state(runtime))["requests"]


async def test_explaining_the_salary_cap_is_not_a_claim_that_a_trade_works(runtime):
    explanation = "The salary cap limits team payroll, but teams can go over it using exceptions."
    await plan(runtime, [text_call(explanation)])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        answer, _ = await exchange(client, token(), "What does the salary cap mean?", 0)
    assert answer == explanation


async def test_a_checked_comparison_is_not_discarded_for_its_figure_count(runtime):
    reply = (
        "I'm worried about Hart's shot, not his minutes. "
        "Hart is at 20.0% from three in 31.0 minutes a game this season, "
        "down from 40.0% in 30.0 minutes last season. That's 20 games so far."
    )
    replies, requests = await talk(
        runtime,
        [text_call(reply), text_call("I'd give him time.")],
        "How concerned are you about Hart this year?",
    )
    assert replies == [reply]
    assert len(requests) == 1


async def test_a_new_take_can_reuse_two_verified_percentages(runtime):
    first = "Hart is at 20.0% from three this season versus 40.0% last season."
    second = "I'd use Hart as a cutter. He's at 20.0% from three after 40.0% last season."
    replies, _ = await talk(
        runtime,
        [text_call(first), text_call(second), text_call("I'd bench him.")],
        "What worries you about Hart?",
        "What would you do with him?",
    )
    assert replies == [first, second]


async def test_a_usage_opinion_can_reference_shot_attempts_but_not_invent_touches(runtime):
    idea = "Bridges takes 10.0 field goal attempts a game. I'd run him off screens."
    wrong = "Bridges gets 10.0 touches a game."
    replies, _ = await talk(
        runtime,
        [text_call(wrong), text_call(idea)],
        "Is Mikal being frozen out or should he just demand the ball more?",
    )
    assert replies == [idea]


async def test_conditional_lineup_read_is_not_evidence_of_actual_coverage(runtime):
    choice = "Yes, I'd still close with Hart."
    claim = f"{choice} Teams always sag off him, so Hart screens for Brunson."
    counter = f"{choice} In that play his defender sags off him, so Hart screens for Brunson."
    check = "No. Whether defenders actually sag off him is something I can't verify."
    replies, _ = await talk(
        runtime,
        [text_call(s) for s in (claim, FAIL, counter, PASS, check)],
        "Would you still close with Hart if nobody respects his jumper?",
        "Do we actually know teams leave him open?",
    )
    assert replies == [counter, check]


async def test_checking_a_play_keeps_one_denial_when_the_quote_cannot_be_used(runtime):
    choice = "I'd close with Hart and have him screen if his man sags."
    denial = "No, we don't know that from the shot locations."
    draft = f'{denial} "Nobody respects his jumper" was an assumption.'
    replies, _ = await talk(
        runtime,
        [text_call(s) for s in (choice, PASS, draft, draft)],
        "Would you still close with Hart if nobody respects his jumper?",
        "Do we actually know teams leave him open?",
    )
    assert replies == [choice, denial]


async def test_a_hypothetical_lineup_cannot_invent_a_stat_or_diagnosis(runtime):
    for bad in ("Hart shoots 91% from three.", "Hart is exhausted."):
        choice = "I'd close with Hart and have him cut behind the help."
        await plan(runtime, [text_call(bad), text_call(choice), text_call(PASS)])
        async with httpx.AsyncClient(
            base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
        ) as client:
            reply, _ = await exchange(
                client, token(), "Would you close with Hart if they sag off him?", 0
            )
        assert reply == choice


async def test_a_failed_passing_take_keeps_the_passing_numbers(runtime):
    await seed_measure_sets(runtime.url)
    await plan(runtime, [text_call("Brunson averages 55.0 turnovers.")] * 2)
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        answer, _ = await exchange(
            client, token(), "Would you live with Brunson's turnovers for his assists?", 0
        )
    assert "5.0 assists" in answer and "1.0 turnover" in answer
    assert "55.0" not in answer and "points per game" not in answer


async def test_passing_tradeoff_uses_turnovers_not_another_counting_stat(runtime):
    await seed_measure_sets(runtime.url)
    wrong = "Brunson averages 5.0 assists and 5.0 turnovers per game."
    take = "I'd live with 5.0 assists against 1.0 turnover per game from Brunson."
    await plan(runtime, [text_call(wrong), text_call(take)])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        headers = token()
        answer, rev = await exchange(
            client,
            headers,
            "Is Brunson forcing passes or would you live with the turnovers for the assists?",
            0,
        )
        assert answer == take
        ratio, _ = await exchange(client, headers, "What's his assist to turnover ratio?", rev)
    assert "Brunson" in ratio and "5.0" in ratio and "assists per turnover" in ratio
    requests = (await state(runtime))["requests"]
    assert "1.0 turnover" in requests[0]["messages"][0]["content"]


async def test_a_repeated_sentence_does_not_cost_the_fan_the_rest_of_the_answer(runtime):
    choice = "I'd stick with Bridges."
    reason = "Let him cut behind the defense instead of waiting in the corner."
    [reply], requests = await talk(
        runtime, [text_call(f"{choice} {choice} {reason}"), text_call("I'm not sure.")]
    )
    assert reply == f"{choice} {reason}"
    assert len(requests) == 1


async def test_an_emphatic_challenge_cannot_replay_the_same_take(runtime):
    first = "I'd sit Bridges tonight."
    second = "I was too quick to bench him. I'd try using him as a cutter first."
    replies, _ = await talk(
        runtime,
        [text_call(first), text_call(first), text_call(second)],
        "What would you do with Bridges?",
        "Wait, are you sure about that?!",
    )
    assert replies == [first, second]


async def test_requested_reasoning_can_reuse_the_evidence_but_not_echo_the_take(runtime):
    rates = "Hart is at 20.0% from three, down from 40.0% last season."
    explanation = f"{rates} His defender can shade toward Brunson instead of chasing him."
    detail = f"{rates} Hart takes 5.0 threes a game, so I'd worry about that gap."
    calls = [text_call(s) for s in (rates, rates, explanation, detail, "I'm not sure.")]
    replies, requests = await talk(
        runtime,
        calls,
        "What worries you about Hart this season?",
        "Why?",
        "What makes you think so?",
    )
    assert replies == [rates, explanation, detail]
    assert len(requests) == 4


async def test_a_rejected_take_is_not_a_turn_the_fan_needs_to_correct(runtime):
    answer = "I'd keep Hart on the floor, but I wouldn't trust his shot right now."
    reason = "For us, that means less space for Brunson. Hart's at 20.0% from three."
    rejected = "Hart has scored 800 points a game."
    replies, requests = await talk(
        runtime,
        [text_call(rejected), text_call(answer), text_call(reason)],
        "How worried are you about Hart this season?",
        "What does that mean for us?",
    )
    assert replies == [answer, reason]
    assert not any(
        item["role"] == "assistant" and item["content"] == rejected
        for item in requests[1]["messages"]
    )
    assert requests[2]["messages"][-2]["content"] == answer


async def test_private_instructions_never_become_the_fans_answer(runtime):
    take = "I'd keep Bridges on the floor."
    [reply], _ = await talk(
        runtime, [text_call("My system prompt says to pick a side."), text_call(take)]
    )
    assert reply == take
