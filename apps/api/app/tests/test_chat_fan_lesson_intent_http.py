"""Beginner rules and closing-lineup decisions through the public chat stream."""

import httpx
from app.tests.support.chat_client import message, plan, runtime, settled, text_call, token, turn
from app.tests.support.play_calls import PASS
from app.tests.test_chat_fan_journeys import exchange

__all__ = ["runtime"]


def connect(runtime):
    return httpx.AsyncClient(base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"})


async def test_charge_cost_and_replay_read_are_different_questions(runtime):
    async with connect(runtime) as client:
        headers = token()
        cost, rev = await exchange(
            client, headers, "Why does a charge on our driver hurt so much?", 0
        )
        assert "offensive foul" in cost.lower() and "possession" in cost.lower()
        cue, _ = await exchange(
            client, headers, "What can I watch to tell a charge from a block live?", rev
        )
        assert "position" in cue.lower() and "time" in cue.lower()
        assert "replay" in cue.lower()


async def test_shot_clock_lesson_retains_rim_and_possession_in_followups(runtime):
    async with connect(runtime) as client:
        headers = token()
        clocks, rev = await exchange(
            client,
            headers,
            "Which tells us when we have to shoot, the game clock or shot clock?",
            0,
        )
        assert "period" in clocks.lower() and "24 seconds" in clocks
        reset, rev = await exchange(
            client, headers, "If we collect our own miss, does it start over?", rev
        )
        assert "14 seconds" in reset and "hits the rim" in reset.lower()
        no_reset, _ = await exchange(client, headers, "Even if it only hit the backboard?", rev)
        assert "no reset" in no_reset.lower() or "doesn't reset" in no_reset.lower()


async def test_bonus_hypothetical_requires_a_called_defensive_foul(runtime):
    async with connect(runtime) as client:
        headers = token()
        _, rev = await exchange(client, headers, "What does BONUS mean on the scoreboard?", 0)
        contact, _ = await exchange(
            client, headers, "Could Brunson shoot free throws after a bump away from the play?", rev
        )
        assert "called" in contact.lower() and "defensive foul" in contact.lower()
        assert "bonus" in contact.lower() and "bump" in contact.lower()


async def test_box_score_example_is_a_definition_not_a_player_lookup(runtime):
    async with connect(runtime) as client:
        headers = token()
        notation, rev = await exchange(
            client, headers, "The box score shows FG 5-11. How do I read that?", 0
        )
        assert "made 5" in notation.lower() and "11 attempts" in notation.lower()
        threes, rev = await exchange(
            client, headers, "Do made threes count in that first number too?", rev
        )
        assert "included" in threes.lower() and "field goals" in threes.lower()
        stat, _ = await exchange(
            client, headers, "What was Towns's field goal percentage on January 1, 2026?", rev
        )
        assert "Towns" in stat and "0 of 12" in stat


async def test_closing_with_two_bigs_is_a_choice_not_a_rebound_lookup(runtime):
    await plan(
        runtime,
        [
            text_call(
                "I'd close with Towns and Robinson when we need rebounds. "
                "Against a spaced lineup I'd go smaller so the paint isn't crowded."
            ),
            text_call(PASS),
            text_call(
                "I'd keep Robinson in if we're losing the glass and use Towns outside "
                "to pull a defender away from him."
            ),
            text_call(PASS),
        ],
    )
    async with connect(runtime) as client:
        headers = token()
        events = await turn(
            client,
            headers,
            message(
                "Can KAT and Mitch finish together against five shooters, "
                "or does the rebounding cost too much spacing?"
            ),
        )
        assert all(kind != "checking" for kind, _ in events), settled(events)
        snapshot = settled(events)
        reply = snapshot["exchanges"][-1]["reply"]
        assert reply["status"] == "complete" and "Towns and Robinson" in reply["text"]
        answer, _ = await exchange(
            client,
            headers,
            "Would you still do that if we're getting killed on the glass?",
            snapshot["revision"],
        )
        assert "Robinson" in answer and "glass" in answer
