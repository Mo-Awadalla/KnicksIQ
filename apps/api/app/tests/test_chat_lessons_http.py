"""Basketball lessons and rules on the public chat stream."""

import re

import httpx
from app.tests.support.chat_client import plan, runtime, text_call, token
from app.tests.support.play_calls import PASS
from app.tests.test_chat_fan_journeys import exchange

__all__ = ["runtime"]


def connect(runtime):
    return httpx.AsyncClient(base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"})


async def test_shot_clock_reset_depends_on_the_rim(runtime):
    async with connect(runtime) as client:
        headers = token()
        reset, rev = await exchange(
            client, headers, "Does the shot clock reset when we grab our own miss?", 0
        )
        assert "14 seconds" in reset and "rim" in reset.lower()
        airball, _ = await exchange(client, headers, "What if it was an airball?", rev)
        assert "no reset" in airball.lower() or "doesn't reset" in airball.lower()


async def test_asking_how_many_distinguishes_rule_timing_from_an_archive_stat(runtime):
    async with connect(runtime) as client:
        headers = token()
        clock, rev = await exchange(
            client, headers, "How many seconds does the NBA shot clock start with?", 0
        )
        assert "24 seconds" in clock
        stat, _ = await exchange(
            client, headers, "How many assists did Towns have on January 1, 2026?", rev
        )
        assert "Towns" in stat and re.search(r"\b3(?:\.0)? assists\b", stat)


async def test_late_shot_clock_does_not_turn_shot_selection_into_a_rules_lesson(runtime):
    await plan(
        runtime,
        [
            text_call("I'd take the open jumper rather than go into traffic."),
            text_call(PASS),
        ],
    )
    async with connect(runtime) as client:
        answer, _ = await exchange(
            client,
            token(),
            "With the shot clock running low, should Brunson take the open jumper or drive?",
            0,
        )
        assert "open jumper" in answer.lower() and "traffic" in answer.lower()
        assert "violation" not in answer.lower()


async def test_bonus_does_not_replace_the_intentional_foul_tradeoff(runtime):
    await plan(
        runtime,
        [
            text_call(
                "If the shot clock runs out first, I'd defend instead of giving up free throws."
            ),
            text_call(PASS),
            text_call(
                "If they can run out the game clock, I'd foul to leave time for a last shot."
            ),
            text_call(PASS),
        ],
    )
    async with connect(runtime) as client:
        headers = token()
        defend, rev = await exchange(
            client,
            headers,
            "Should we foul if we're down a point and their team is in the bonus?",
            0,
        )
        assert "defend instead" in defend.lower() and "shot clock" in defend.lower()
        foul, _ = await exchange(
            client, headers, "What if they can run the whole game clock out instead?", rev
        )
        assert "foul" in foul.lower() and "time" in foul.lower()


async def test_fans_can_invite_pushback_without_requesting_an_archive_stat(runtime):
    await plan(
        runtime,
        [
            text_call("I'd use Anunoby, but a quicker guard might be better at chasing a shooter."),
            text_call(PASS),
        ],
    )
    async with connect(runtime) as client:
        answer, _ = await exchange(
            client,
            token(),
            "I'd have Anunoby guard their best scorer every night. Am I wrong?",
            0,
        )
        assert all(word in answer.lower() for word in ("anunoby", "quicker", "shooter"))


async def test_bonus_goes_to_the_team_being_fouled(runtime):
    async with connect(runtime) as client:
        headers = token()
        fouls, rev = await exchange(
            client, headers, "Why do some fouls give the Knicks free throws but others don't?", 0
        )
        assert "shooting" in fouls.lower() and "inbound" in fouls.lower()
        bonus, _ = await exchange(client, headers, "If Boston is in the bonus, who shoots?", rev)
        assert re.search(r"\bBoston (?:shoots|gets)\b", bonus) or re.search(
            r"\bteam in the bonus (?:shoots|gets)\b", bonus.lower()
        ), bonus
        assert "opponent" in bonus.lower() or "knicks" in bonus.lower()


async def test_charge_does_not_require_motionless_feet(runtime):
    async with connect(runtime) as client:
        headers = token()
        calls, rev = await exchange(
            client,
            headers,
            "How do you tell a blocking foul from a charge?",
            0,
        )
        assert "legal" in calls.lower() and "contact" in calls.lower()
        moving, _ = await exchange(client, headers, "What if the defender is still sliding?", rev)
        assert "sideways" in moving.lower() and "back" in moving.lower()
        assert "toward" in moving.lower() and "position" in moving.lower()


async def test_defensive_lane_rule_distinguishes_who_has_the_ball(runtime):
    async with connect(runtime) as client:
        headers = token()
        rule, rev = await exchange(
            client, headers, "Is it legal for a defender to stand in the paint all possession?", 0
        )
        assert "three seconds" in rule.lower() and "arm's length" in rule.lower()
        pass_, rev = await exchange(
            client, headers, "What if the player he's guarding passes the ball?", rev
        )
        assert "arm's length" in pass_.lower() and "leave" in pass_.lower()
        outside, _ = await exchange(
            client, headers, "Is it legal for the defender to stand just outside the lane?", rev
        )
        assert "outside" in outside.lower() and "doesn't apply" in outside.lower()


async def test_offense_can_attack_a_sagging_defender_without_a_rule_detour(runtime):
    await plan(
        runtime,
        [
            text_call("I'd let Hart cut behind the defender instead of forcing a jumper."),
            text_call(PASS),
            text_call("Have Hart cut to the basket behind that defender for a pass."),
            text_call(PASS),
        ],
    )
    async with connect(runtime) as client:
        headers = token()
        _, rev = await exchange(client, headers, "Should Hart take every open jumper?", 0)
        answer, _ = await exchange(
            client,
            headers,
            "But how should Hart get open if his defender is camping in the lane?",
            rev,
        )
        assert "hart" in answer.lower() and "cut" in answer.lower()
        assert "seconds" not in answer.lower()


async def test_screen_judgment_distinguishes_moving_with_and_into_the_defender(runtime):
    async with connect(runtime) as client:
        headers = token()
        rule, rev = await exchange(
            client, headers, "Is a screen from beyond the baseline legal on an inbound?", 0
        )
        assert "endline" in rule.lower() and "can't" in rule.lower()
        moving, _ = await exchange(
            client,
            headers,
            "What if the screener stays inbounds and moves in the same direction as the defender?",
            rev,
        )
        assert "same direction" in moving.lower() and "path" in moving.lower()
        assert "sideways" in moving.lower() or "laterally" in moving.lower()
