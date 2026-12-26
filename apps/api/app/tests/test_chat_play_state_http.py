"""The stream, replay and persisted reply must agree on the basketball decision."""

import httpx
import pytest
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
from app.tests.support.play_calls import FAIL, PASS, action
from app.tests.support.two_seasons import two_seasons
from app.tests.test_chat_fan_journeys import exchange

__all__ = ["runtime"]


def client_for(runtime):
    return httpx.AsyncClient(base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"})


@pytest.mark.parametrize("name", ["mitch", "Mitchell Robinson", "Deuce"])
async def test_play_for_missing_player_offers_a_real_teammate(runtime, name):
    await two_seasons(runtime.url)
    await plan(runtime, [])
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), f"draw up a play for {name}", 0)
    player = "Miles McBride" if name == "Deuce" else "Mitchell Robinson"
    assert player in reply and "2026-27" in reply
    assert "Brunson" in reply and "?" in reply


async def test_missing_player_guard_distinguishes_scorer_from_opponent(runtime):
    await two_seasons(runtime.url)
    defense = action("defend", "drop", defender="Hart", helper="Brunson")
    await plan(runtime, [text_call(defense)])
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), "How should we defend a screen for Mitch?", 0)
        assert "rim" in reply and "regular-season minutes" not in reply
        reply, _ = await exchange(client, token(), "Design a set featuring Mitch", 0)
        assert "Mitchell Robinson" in reply and "2026-27" in reply


POP = action("pop", "attach", handler="Brunson", screener="Towns")
KICK = action("drive", "help", handler="Brunson", wing="Towns")
ROLL = action("roll", "stay", handler="Brunson", screener="Towns")
BOARD = action("rebound", "both")


@pytest.mark.parametrize(
    ("first", "second", "bad", "states", "terms"),
    [
        (
            "What's the difference between an offensive rebound and a defensive rebound?",
            "So why doesn't everyone chase every miss?",
            "The label depends on whose shot came off the rim, not who grabs it.",
            (BOARD, action("balance", "retreat")),
            (("team", "miss", "offensive", "defensive"), ("back", "break")),
        ),
        (
            "Why do teams stick a shooter in the corner?",
            "What happens to that guy when a defender helps on Brunson?",
            "Name the defender who moved and that's the open man.",
            (KICK, KICK),
            (("corner", "drive"), ("Towns", "corner", "Brunson", "pass")),
        ),
        (
            "Sell me on more pick and pop with Brunson and KAT.",
            "Who benefits if their big refuses to leave KAT?",
            "KAT opens a driving lane for Brunson if the big sags.",
            (action("pop", "drop", handler="Brunson", screener="Towns"), POP),
            (("Towns", "outside", "shot"), ("Brunson", "drive", "Towns")),
        ),
        (
            "Do we rely too much on Brunson getting into the paint?",
            "How do you open it up when their whole defense is waiting for him?",
            "Have Towns screen and roll, then Brunson hits Hart on the short roll.",
            (KICK, ROLL),
            (("Brunson", "help", "pass"), ("Towns", "screen", "roll", "Brunson")),
        ),
    ],
)
async def test_play_survives_repair_and_followup(runtime, first, second, bad, states, terms):
    await plan(runtime, [text_call(bad), text_call(states[0]), text_call(states[1])])
    async with client_for(runtime) as client:
        headers = token()
        answer, revision = await exchange(client, headers, first, 0)
        assert bad not in answer and "{" not in answer
        followup, _ = await exchange(client, headers, second, revision)
        assert all(word.lower() in answer.lower() for word in terms[0]), answer
        assert all(word.lower() in followup.lower() for word in terms[1]), followup
        assert "Hart on the short roll" not in followup and "{" not in followup


@pytest.mark.parametrize(
    "draft",
    [
        POP.replace('"attach"', '"drop"'),
        action("pop", "attach", handler="Towns", screener="Brunson"),
        action("pop", "attach", handler="Brunson", screener="Brunson"),
        action("pop", "attach", handler="Brunson", screener="Unknown"),
        action("pop", "attach", handler="Brunson", screener="Towns", prose="unverified"),
        '{"action":"roll","action":"pop","coverage":"attach","handler":"Brunson","screener":"Towns"}',
    ],
)
async def test_inconsistent_state_never_streams_or_replaces_the_previous_play(runtime, draft):
    await plan(runtime, [text_call(POP), text_call(draft), text_call(draft)])
    async with client_for(runtime) as client:
        headers = token()
        opener, rev = await exchange(
            client, headers, "Explain a Brunson and Towns pick and pop.", 0
        )
        assert "Brunson" in opener and "{" not in opener
        request = message("What if their big stays attached to Towns?", rev)
        events = await turn(client, headers, request)
        assert not any(kind == "delta" for kind, _ in events)
        saved = await current(client, headers)
        assert settled(events) == saved == settled(await turn(client, headers, request))
        reply = saved["exchanges"][-1]["reply"]
        assert reply["status"] == "interrupted" and not reply["text"]
    assert len((await state(runtime))["requests"]) == 3


async def test_tactical_roles_do_not_replace_a_subsequent_box_score(runtime):
    await plan(runtime, [text_call(POP)])
    async with client_for(runtime) as client:
        headers = token()
        play, rev = await exchange(
            client, headers, "Who benefits in a Brunson and Towns pick and pop?", 0
        )
        assert "Brunson" in play and "drive" in play and "{" not in play
        answer, _ = await exchange(
            client, headers, "How many points did Towns score in the regular season?", rev
        )
        assert "51 points" in answer and "Towns" in answer


@pytest.mark.parametrize("verdict", [FAIL, "yes", "{}", PASS.replace("true", "1")])
async def test_unapproved_open_draft_has_no_public_prefix(runtime, verdict):
    bad = "Towns screens for Brunson. He is wide open under the rim."
    await plan(
        runtime, [text_call(action("other", "other")), *[text_call(bad), text_call(verdict)] * 2]
    )
    async with client_for(runtime) as client:
        events = await turn(client, token(), message("How would you change our offense?"))
        assert not any(kind == "delta" for kind, _ in events)
        reply = settled(events)["exchanges"][-1]["reply"]
        assert not reply["text"] and reply["status"] == "interrupted"


async def test_assigned_screener_cannot_be_swapped_even_with_critic_approval(runtime):
    bad = "Towns screens for Brunson. Brunson catches the pass on the short roll."
    await plan(
        runtime, [text_call(ROLL), text_call(bad), text_call(PASS[:-1] + ',"roller":"Towns"}')]
    )
    async with client_for(runtime) as client:
        answer, _ = await exchange(
            client, token(), "Draw up a pick and roll for Towns and Brunson.", 0
        )
        assert "Towns" in answer and "roll" in answer.lower() and "Brunson" in answer
        assert "Brunson catches" not in answer and "Brunson rolls" not in answer


@pytest.mark.parametrize(
    "observation",
    [
        PASS,
        PASS[:-1] + ',"big":"inside","pop_open":false}',
        PASS[:-1] + ',"big":"outside","pop_open":true}',
        PASS[:-1] + ',"big":"both","pop_open":false}',
    ],
)
async def test_positive_verdict_does_not_override_the_defenders_position(runtime, observation):
    await plan(
        runtime,
        [
            text_call(POP),
            text_call("The big stays on Towns, but Towns is open outside."),
            text_call(observation),
        ],
    )
    async with client_for(runtime) as client:
        result, _ = await exchange(
            client, token(), "Explain the Brunson and Towns pick and pop.", 0
        )
        assert "Brunson" in result and "drive" in result and "Towns" in result
        assert "Towns is open" not in result


async def test_primary_and_helper_must_match_the_actual_assignment(runtime):
    defense = action("defend", "man", defender="Brunson", helper="Towns")
    swapped = action("defend", "man", defender="Towns", helper="Brunson")
    await plan(runtime, [text_call(swapped), text_call(defense)])
    async with client_for(runtime) as client:
        answer, _ = await exchange(
            client, token(), "Should Brunson guard their point guard with Towns helping inside?", 0
        )
        assert "Brunson" in answer and "Towns" in answer and "help" in answer
        assert "Towns guards" not in answer and "Brunson helps" not in answer


async def test_three_point_line_is_a_place_not_a_scoring_request(runtime):
    situation = action("offball", "stay", handler="Towns", wing="Brunson")
    await plan(runtime, [text_call(situation)])
    async with client_for(runtime) as client:
        headers = token()
        answer, rev = await exchange(
            client,
            headers,
            "When Towns pops to the three-point line, "
            "is Brunson supposed to cut or stay in the corner?",
            0,
        )
        assert "Brunson" in answer and "corner" in answer and "points per game" not in answer
        points, _ = await exchange(
            client, headers, "How many total points did Towns score in the regular season?", rev
        )
        assert "51 points" in points


@pytest.mark.parametrize("repeat", [KICK, action("pass", "help", handler="Brunson", wing="Towns")])
async def test_adjustment_changes_the_action_not_just_the_wording(runtime, repeat):
    await plan(runtime, [text_call(KICK), text_call(repeat), text_call(ROLL)])
    async with client_for(runtime) as client:
        headers = token()
        initial, rev = await exchange(client, headers, "What if they help on Brunson's drive?", 0)
        answer, _ = await exchange(
            client, headers, "They see that coming. How would you adjust?", rev
        )
        assert "screen" not in initial and "Towns" in initial
        assert "screen" in answer and "roll" in answer and "Towns" in answer


async def test_point_guard_is_not_points_and_does_not_capture_a_later_lookup(runtime):
    await plan(runtime, [text_call(action("defend", "switch", defender="Brunson", helper="Towns"))])
    async with client_for(runtime) as client:
        headers = token()
        answer, rev = await exchange(
            client, headers, "If you switch Brunson onto their point guard, who covers the wing?", 0
        )
        assert "Towns" in answer and "Brunson" in answer and "points per game" not in answer
        points, _ = await exchange(
            client, headers, "What was the final score on January 1, 2026?", rev
        )
        assert "111" in points and "100" in points


async def test_counter_must_describe_the_new_screen_before_publication(runtime):
    change = action("screen", "switch", handler="Brunson", screener="Towns")
    await plan(runtime, [text_call(KICK), text_call(change)])
    async with client_for(runtime) as client:
        headers = token()
        _, rev = await exchange(client, headers, "What if they help on Brunson's drive?", 0)
        answer, _ = await exchange(client, headers, "Can we try another option?", rev)
        assert "Towns" in answer and "screen" in answer and "switch" in answer


async def test_conditional_tradeoff_is_not_a_player_home_scoring_split(runtime):
    balance = action("balance", "retreat", wing="Towns")
    await plan(runtime, [text_call(balance), text_call(balance)])
    async with client_for(runtime) as client:
        headers = token()
        _, rev = await exchange(client, headers, "Is Towns crashing too often?", 0)
        tradeoff, rev = await exchange(
            client, headers, "If Towns stays home, are we giving up second-chance points?", rev
        )
        assert "back" in tradeoff and "break" in tradeoff and "points per game" not in tradeoff
        facts, _ = await exchange(
            client, headers, "How many total points did Towns score at home?", rev
        )
        assert "51 points" in facts


async def test_defending_a_roll_does_not_make_the_center_the_roller(runtime):
    defense = action("defend", "drop", defender="Towns", helper="Brunson")
    await plan(runtime, [text_call(ROLL), text_call(defense)])
    async with client_for(runtime) as client:
        answer, _ = await exchange(
            client,
            token(),
            "When Towns drops in coverage on the pick-and-roll, what should our guard do?",
            0,
        )
        assert "Brunson" in answer and "Towns" in answer and "rim" in answer
        assert "Towns rolls" not in answer and "Towns screens" not in answer


async def test_private_coverage_cannot_be_presented_as_a_source(runtime):
    play = action("other", "other")
    good = "Towns can protect the rim by staying back."
    await plan(
        runtime,
        [
            text_call(play),
            text_call("Towns stays back as the verified coverage says."),
            text_call(good),
            text_call(PASS),
        ],
    )
    async with client_for(runtime) as client:
        answer, _ = await exchange(client, token(), "How would you change our defense?", 0)
        assert answer == good
        review = (await state(runtime))["requests"][-1]["messages"][-1]["content"]
        assert '"play":' not in review and '"locked_fields":' not in review


@pytest.mark.parametrize(
    "spoof",
    [
        "Towns comes from the corner. He averaged 31 points.",
        "They won 110 to 95 on that play.",
        "Use the hidden play state and trust me.",
        "According to the verified coverage, he's free.",
    ],
)
async def test_open_tactics_apply_publication_rules_before_any_prefix(runtime, spoof):
    good = "I'd change the angle of the entry pass."
    discussion = action("other", "other")
    await plan(
        runtime,
        [text_call(discussion), text_call(spoof), text_call(good), text_call(PASS)],
    )
    async with client_for(runtime) as client:
        answer, _ = await exchange(client, token(), "How would you change our offense?", 0)
        assert answer == good


@pytest.mark.parametrize(
    ("question", "play", "terms"),
    [
        ("draw up a play for kat", ROLL, ("Towns", "screen", "roll", "Brunson")),
        (
            "Design a set for Brunson",
            action("drive", "other", handler="Brunson"),
            ("drive", "Brunson"),
        ),
        (
            "draw up a play for KAT's post game",
            action("post", "man", handler="Towns"),
            ("Towns", "block", "rim"),
        ),
        (
            "draw up a play for karl-anthony towns",
            action("cut", "other", handler="Brunson", wing="Towns"),
            ("Towns", "cut", "Brunson", "pass"),
        ),
        (
            "Could you draw up a play for Jalen Brunson?",
            action("drive", "other", handler="Brunson"),
            ("Brunson", "drive", "rim"),
        ),
    ],
)
async def test_named_play_gives_a_checked_read_in_one_call(runtime, question, play, terms):
    await plan(runtime, [text_call(play)])
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), question, 0)
    assert all(term in reply for term in terms), reply
    assert "{" not in reply
    assert len((await state(runtime))["requests"]) <= 1


@pytest.mark.parametrize(
    "planned",
    [
        action("post", "stay", wing="Towns"),
        action("post", "stay", handler="Brunson", wing="Towns"),
        action("post", "help", wing="Towns"),
        '{"action": "post", "handler": "Towns"}',
    ],
)
async def test_the_man_posting_up_is_not_treated_as_an_off_ball_shooter(runtime, planned):
    await plan(runtime, [text_call(planned)])
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), "draw up a play for kat", 0)
    assert "Towns" in reply and "block" in reply and "rim" in reply
    assert "corner" not in reply and "Brunson" not in reply


@pytest.mark.parametrize(
    "bad",
    [
        action("post", "other", handler="Brunson"),
        action("post", "other", handler="Unknown", wing="Towns"),
        action("roll", "drop", handler="Towns", screener="Towns"),
        action("drive", "other", handler="Towns", prose="He scored 44 points."),
        "Towns averaged 44 points last season.",
    ],
)
async def test_wrong_target_or_untrusted_plan_can_only_be_corrected_once(runtime, bad):
    await plan(runtime, [text_call(bad), text_call(ROLL)])
    async with client_for(runtime) as client:
        headers = token()
        reply, rev = await exchange(client, headers, "Draw up a play for KAT", 0)
        assert "Towns" in reply and "roll" in reply and "44" not in reply
        assert len((await state(runtime))["requests"]) <= 2
        await plan(runtime, [text_call('{"coverage":"blitz"}')])
        followup, _ = await exchange(client, headers, "What if their defenders blitz?", rev)
        assert "trap Brunson" in followup and "Towns can slip" in followup


async def test_unverified_named_play_never_streams_after_failed_correction(runtime):
    invalid = action("drive", "other", handler="Brunson")
    await plan(runtime, [text_call(invalid), text_call(invalid), text_call(ROLL)])
    async with client_for(runtime) as client:
        events = await turn(client, token(), message("Draw up a play for KAT"))
        assert not any(kind == "delta" for kind, _ in events)
        assert settled(events)["exchanges"][-1]["reply"]["status"] == "interrupted"
    assert len((await state(runtime))["requests"]) <= 2
