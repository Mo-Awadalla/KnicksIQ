import httpx
from app.tests.support.chat_client import plan, runtime, state, text_call, token
from app.tests.support.play_calls import PASS
from app.tests.test_chat_fan_journeys import exchange

__all__ = ["runtime"]


def connect(runtime):
    return httpx.AsyncClient(base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"})


async def test_unidentified_opponent_game_is_not_a_hypothetical_play(runtime):
    await plan(runtime, [])
    async with connect(runtime) as c:
        answer, _ = await exchange(
            c, token(), "Why did the Knicks offense stall against Boston?", 0
        )
        assert "?" in answer and ("game" in answer.lower() or "date" in answer.lower()), answer
    assert not (await state(runtime))["requests"]


async def test_unscripted_second_action_keeps_its_actual_constraint(runtime):
    first = "Towns should stay high so his defender can't sit in the lane."
    second = "If the defender leaves Towns, Brunson can pass back outside before he recovers."
    await plan(runtime, [text_call(first), text_call(PASS), text_call(second), text_call(PASS)])
    async with connect(runtime) as c:
        headers = token()
        got, rev = await exchange(
            c,
            headers,
            "Imagine Brunson has already turned down Towns' screen and driven left. "
            "Does it actually help if Towns follows him straight down the lane?",
            0,
        )
        assert got == first
        again, _ = await exchange(c, headers, "What if the big leaves Towns to stop him?", rev)
        assert again == second


async def test_rules_about_offball_screens_are_not_spacing_takes(runtime):
    await plan(runtime, [])
    async with connect(runtime) as c:
        headers = token()
        rule, rev = await exchange(
            c, headers, "Is a screen from out of bounds legal on an inbound?", 0
        )
        assert "endline" in rule.lower() and "can't" in rule.lower()
        move, _ = await exchange(
            c, headers, "What if the screener moves sideways into the defender?", rev
        )
        assert "contact" in move and "screen" in move


async def test_defensive_lane_exception_is_not_a_player_stat(runtime):
    await plan(runtime, [])
    async with connect(runtime) as c:
        headers = token()
        rule, rev = await exchange(c, headers, "How does defensive three seconds work?", 0)
        assert "guarding" in rule and "lane" in rule
        active, _ = await exchange(
            c, headers, "Does he have to leave if he's actively guarding his man?", rev
        )
        assert "No" in active and "arm's length" in active


async def test_lineup_followup_cannot_replace_both_choices(runtime):
    opener = "I'd choose Towns for his shooting."
    answer = "I'd still use Towns to protect the rim."
    await plan(
        runtime,
        [
            text_call(opener),
            text_call(PASS),
            text_call("I'd still keep Bridges in for the stop."),
            text_call(answer),
            text_call(PASS),
        ],
    )
    async with connect(runtime) as c:
        headers = token()
        _, rev = await exchange(c, headers, "Do you want Towns or Brunson at center?", 0)
        result, _ = await exchange(c, headers, "Now we need a stop. Still your guy?", rev)
        assert result == answer
