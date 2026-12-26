import httpx
from app.tests.support.chat_client import plan, runtime, text_call, token
from app.tests.support.play_calls import PASS, action
from app.tests.test_chat_fan_journeys import exchange

__all__ = ["runtime"]


def connect(runtime):
    return httpx.AsyncClient(base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"})


async def test_reading_the_defender_continues_the_ball_handling_lesson(runtime):
    await plan(
        runtime,
        [
            text_call(action("drive", "other", handler="Brunson", focus="cue")),
            text_call(action("drive", "other")),
        ],
    )
    async with connect(runtime) as client:
        headers = token()
        first, rev = await exchange(
            client, headers, "What should I watch when Brunson has the ball?", 0
        )
        second, _ = await exchange(
            client, headers, "How can I tell when he has his defender beat?", rev
        )
    assert "Brunson" in first and "Brunson" in second and second != first
    assert "hip" in second and "behind" in second


async def test_switch_everything_requires_a_judgment_not_a_definition(runtime):
    choice = (
        "I'd switch similar-sized defenders, not every screen. Switching takes away quick "
        "pull-ups, but it can strand the smallest guard against a big near the rim."
    )
    await plan(
        runtime,
        [
            text_call(action("defend", "switch")),
            text_call(choice),
            text_call(PASS),
        ],
    )
    async with connect(runtime) as client:
        answer, _ = await exchange(
            client, token(), "Why not switch everything to protect our guards on defense?", 0
        )
    assert "not every screen" in answer and "pull-ups" in answer and "smallest guard" in answer


async def test_unassigned_coverage_does_not_invent_defenders_or_require_named_roles(runtime):
    read = "I'd have the guard fight over the screen and the big drop to take away the lob."
    await plan(
        runtime,
        [
            text_call(action("defend", "other")),
            text_call("I'd have Brunson trap with Towns."),
            text_call(read),
            text_call(PASS),
        ],
    )
    async with connect(runtime) as client:
        reply, _ = await exchange(client, token(), "How do we guard the pick and roll?", 0)
    assert reply == read


async def test_coverage_adjustment_stays_on_defense(runtime):
    proposed = "I'd have the big show at the screen, then recover to the roller."
    await plan(
        runtime,
        [
            text_call(action("defend", "man", defender="Brunson")),
            text_call(action("roll", "stay", handler="Brunson", screener="Towns")),
            text_call(action("defend", "other")),
            text_call(proposed),
            text_call(PASS),
        ],
    )
    async with connect(runtime) as client:
        headers = token()
        _, rev = await exchange(client, headers, "Should Brunson guard their wing?", 0)
        answer, _ = await exchange(
            client,
            headers,
            "What coverage would you go to if that keeps giving up open jumpers?",
            rev,
        )
    assert "recover to the roller" in answer and "screen for Brunson" not in answer


async def test_crashing_exception_assigns_the_other_transition_job(runtime):
    answer = "I'd let Towns chase the miss if he's inside, with Brunson getting back at the shot."
    await plan(
        runtime,
        [
            text_call(action("balance", "retreat", wing="Brunson")),
            text_call(action("balance", "crash", wing="Towns")),
            text_call(answer),
            text_call(PASS),
        ],
    )
    async with connect(runtime) as client:
        headers = token()
        _, rev = await exchange(client, headers, "Who gets back when we crash the glass?", 0)
        result, _ = await exchange(
            client, headers, "Would you give Towns a different rule from the other wings?", rev
        )
    assert "Towns chase" in result and "Brunson getting back" in result


async def test_off_ball_counter_cannot_inherit_the_wrong_ball_handler(runtime):
    opener = "Keep Towns handling and bring Brunson up from the corner for a handoff."
    swapped = "Have Brunson bring it up and hand the ball to Towns."
    answer = "Have Towns dribble toward Brunson and make the sagging defender guard the handoff."
    wrong_roles = PASS[:-1] + ',"handler":"Brunson"}'
    right_roles = PASS[:-1] + ',"handler":"Towns"}'
    await plan(
        runtime,
        [
            text_call(opener),
            text_call(PASS),
            text_call(swapped),
            text_call(wrong_roles),
            text_call(answer),
            text_call(right_roles),
        ],
    )
    async with connect(runtime) as client:
        headers = token()
        _, rev = await exchange(
            client,
            headers,
            "Run the offense through Towns with Brunson off the ball. What would you try?",
            0,
        )
        result, _ = await exchange(
            client, headers, "What if Towns' defender sags away from him?", rev
        )
    assert result == answer and "Brunson bring it up" not in result


async def test_pick_and_roll_lesson_defines_the_two_jobs(runtime):
    await plan(runtime, [text_call(action("roll", "drop", handler="Brunson", screener="Towns"))])
    async with connect(runtime) as client:
        answer, _ = await exchange(client, token(), "What is a pick and roll?", 0)
    assert "screen is" in answer.lower() and "roll means" in answer.lower()
    assert "Towns" in answer and "Brunson" in answer and "toward the basket" in answer


async def test_adjustment_timing_looks_for_the_repeated_defensive_breakdown(runtime):
    answer = (
        "I'd change it once the screen keeps freeing the shooter even when the Knicks "
        "execute the call. Have Towns show higher if Brunson can't get over the screen."
    )
    await plan(
        runtime,
        [
            text_call(action("defend", "drop", defender="Towns", helper="Brunson")),
            text_call(action("roll", "drop", handler="Brunson", screener="Towns")),
            text_call(action("defend", "drop", defender="Towns", helper="Brunson")),
            text_call(answer),
            text_call(PASS[:-1] + ',"primary":"Towns","helper":"Brunson"}'),
        ],
    )
    async with connect(runtime) as client:
        headers = token()
        _, rev = await exchange(
            client, headers, "When Towns drops, should Brunson chase over the screen?", 0
        )
        result, _ = await exchange(
            client,
            headers,
            "If their play keeps beating us, how long do you wait to change the play?",
            rev,
        )
    assert "execute the call" in result and "show higher" in result.lower()
