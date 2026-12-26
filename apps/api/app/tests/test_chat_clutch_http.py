"""Questions about closing games are answered with clutch stats, never full-season ones."""

import httpx
import pytest
from app.tests.support.chat_client import plan, runtime, state, text_call, token
from app.tests.support.clutch_plays import clutch_plays
from app.tests.support.two_seasons import two_seasons
from app.tests.test_chat_fan_journeys import exchange

__all__ = ["runtime"]

QUESTION = "why do we keep losing close games"
GOOD = "We're 1-7 in the clutch after going 6-2 last season."
SEASON = "the Knicks are 9-11"
CLUTCH = "the Knicks are 1-7"


async def ask(runtime, calls, *questions, plays=True):
    await two_seasons(runtime.url)
    if plays:
        await clutch_plays(runtime.url)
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


def briefing(request):
    return request["messages"][0]["content"]


async def test_the_chat_is_told_the_clutch_totals_and_no_season_stats(runtime):
    [reply], [request] = await ask(runtime, [text_call(GOOD)])
    assert reply == GOOD
    told = briefing(request)
    for fact in (
        "the Knicks are 1-7 in 8 games",
        "They hit 56.2% of their shots, 18 of 32, and 1 of 2 at the line",
        "Opponents hit 100.0% of theirs, 17 of 17, and 28 of 28 at the line",
        "outscored 78 to 48",
        "2 games this season have no usable play-by-play",
        "finished 6-2 in 8 games",
        "They hit 80.0% of their shots, 16 of 20, and 24 of 24 at the line",
        "Opponents hit 57.1% of theirs, 16 of 28, and 8 of 8 at the line",
        "Jalen Brunson: this season 10 of 24 shots",
        "last season 14 of 18 shots",
        "Landry Shamet: this season 7 of 7 shots",
    ):
        assert fact in told, told
    assert "26.0 points" not in told and SEASON not in told


@pytest.mark.parametrize(
    "bad",
    [
        "Brunson is at 26.0 points a game.",  # a full-season number
        "Brunson is 14 of 18 late.",  # last season's shots given as this season's
        "Brunson is 14 of 18 from the field this season.",
        "Brunson is 10 of 24 at the line.",  # the right player, wrong kind of shot
        "Hart hit 1 of 2 from the field.",
        "He hit 1 of 2 at the line, so he's getting there less often.",
        "A lower free throw percentage means he isn't getting there as often.",
        "Brunson is 7 of 7 late.",  # Shamet's shots
        "Brunson is shooting 41.7% late.",  # a percentage without its shots
        "We're 6-2 in the clutch.",
        "In games decided by five or fewer we're 1-7.",
        "We've made 17 of 17 late.",  # the opponents' shots
        "Teams are 18 of 32 against us late.",  # our shots
        "Shamet has been automatic late.",  # seven shots can't show that
        "Shamet is ice cold in the clutch.",
        "We're hitting 100.0% of our shots late.",  # the opponents' number
        "Brunson is down to 30 points from 48 last season.",  # totals from different game counts
        "That's a real change, not bad luck.",  # eight games can't show that
        "It's not just noise.",
        "Thibs has to fix that.",  # he no longer coaches this team
        "Brunson's attempts dropped way down from last season.",  # fewer games, not fewer shots
        "Our free throws have held up late.",  # 1 of 2 after 24 of 24
        "Teams hit 57.1% against us, down from 100.0% this season.",  # backwards in time
        "The defense is the problem, and it shows up most in Brunson, 10 of 24.",
        "Opponents' shooting was a smaller swing than Brunson's.",
        "Brunson's the guy who's had the ball late all along.",
    ],
)
async def test_a_wrong_clutch_claim_is_rewritten(runtime, bad):
    [reply], requests = await ask(runtime, [text_call(f"{GOOD} {bad}"), text_call(GOOD)])
    assert reply == GOOD
    assert len(requests) == 2


@pytest.mark.parametrize(
    "good",
    [
        "Brunson is 10 of 24 late, after 14 of 18 last season.",
        "Our clutch record is 1-7.",
        "Brunson is 10 of 24 from the field, while Hart is 1 of 2 at the line.",
        "Hart hit 1 of 2 at the line.",
        "We can't tell whether he's getting to the line as often.",
        "Teams are 17 of 17 against us in the last five minutes.",
        "Brunson has gone cold late, 10 of 24, while Shamet is 7 of 7.",
        "Shamet is 7 of 7, but that's a small sample, so I wouldn't call him clutch yet.",
        "We've been outscored 78 to 48 in those spots.",
        "Teams are hitting 100.0% of their shots against us, up from 57.1% last season.",
        "It could be bad luck, and 8 games can't settle that.",
        "2 games have no usable play-by-play.",
        "We're not getting stops, and on our end Brunson is 10 of 24.",
    ],
)
async def test_a_true_clutch_claim_is_shown(runtime, good):
    [reply], requests = await ask(runtime, [text_call(good)])
    assert reply == good
    assert len(requests) == 1


@pytest.mark.parametrize(
    "question",
    [
        "why can't we close games out",
        "we always choke man",
        "who do you want taking the last shot",
        "is brunson still clutch",
        "why do we blow every lead late",
        "who do you trust in crunch time",
        "why do we fall apart in the fourth",
        "how many points does brunson have in the clutch",
        "what's our record in close games",
        "why can't we finish anybody off",
        "who do you want with the ball late",
        "hart shouldn't be out there late",
        "are we bad at closing or is it one guy",
        "do we miss free throws late",
        "our offense dies in the last five minutes",
        "every time it's close we lose",
        "do we fold under pressure",
    ],
)
async def test_every_way_of_asking_gets_clutch_stats(runtime, question):
    [reply], [request] = await ask(runtime, [text_call(GOOD)], question)
    assert reply == GOOD
    assert CLUTCH in briefing(request)


async def test_a_follow_up_stays_on_clutch_until_the_fan_moves_on(runtime):
    _, requests = await ask(
        runtime,
        [text_call(GOOD)] * 2 + [text_call("I'd move Bridges.")] * 2,
        QUESTION,
        "what about shamet",
        "ok who would you trade",
        "why him",
    )
    told = [briefing(request) for request in requests]
    assert [CLUTCH in t for t in told] == [True, True, False, False]
    assert [SEASON in t for t in told] == [False, False, True, True]


async def test_without_plays_only_the_close_game_record_is_given(runtime):
    draft = "We're 1-7 in games decided by five or fewer, after 6-2 last season."
    [reply], [request] = await ask(runtime, [text_call(draft)], plays=False)
    assert reply == draft
    told = briefing(request)
    assert "1-7 in games decided by five or fewer" in told
    assert "26.0 points" not in told and "at home" not in told


async def test_final_margins_do_not_establish_a_clutch_record(runtime):
    wrong = "Our clutch record is 1-7."
    close = "We went 1-7 in games decided by five or fewer."
    [reply], requests = await ask(runtime, [text_call(wrong), text_call(close)], plays=False)
    assert reply == close
    assert len(requests) == 2


async def test_when_no_draft_is_true_the_fan_still_gets_the_real_numbers(runtime):
    [reply], requests = await ask(runtime, [text_call("Brunson is 3 of 50 late.")] * 3)
    assert len(requests) <= 2
    assert "1-7" in reply and "18 of 32" in reply and "17 of 17" in reply


@pytest.mark.parametrize("follow_up", ["how many", "how many has he hit"])
async def test_a_short_how_many_is_about_the_clutch_shots_just_mentioned(runtime, follow_up):
    _, requests = await ask(
        runtime, [text_call(GOOD)] * 2, "shamet hits every shot in the clutch", follow_up
    )
    assert [CLUTCH in briefing(request) for request in requests] == [True, True]


@pytest.mark.parametrize("echo", [GOOD, GOOD.upper(), GOOD + " Brunson is 3 of 50 late."])
async def test_challenging_an_answer_gets_a_fresh_explanation(runtime, echo):
    clearer = "The record is real, but it doesn't tell us who was at fault."
    calls = [text_call(s) for s in (GOOD, echo, clearer)]
    replies, _ = await ask(runtime, calls, QUESTION, "you sure?")
    assert replies == [GOOD, clearer]


async def test_failed_player_drafts_return_the_requested_players_clutch_sample(runtime):
    invalid = text_call("Shamet made 22 of 25.")
    replies, _ = await ask(runtime, [text_call(GOOD), invalid, invalid], QUESTION, "and Shamet?")
    assert "Shamet" in replies[1] and "7 of 7" in replies[1]
    assert "too few" in replies[1] and "22 of 25" not in replies[1]


async def test_player_followup_does_not_return_only_the_surviving_caveat(runtime):
    invalid = text_call("Shamet made 22 of 25. His shooting tells us nothing about the defense.")
    replies, _ = await ask(runtime, [text_call(GOOD), invalid, invalid], QUESTION, "and Shamet?")
    assert "7 of 7" in replies[1] and "Shamet" in replies[1] and "22 of 25" not in replies[1]


async def test_trimming_a_bad_stat_does_not_leave_only_a_dismissal(runtime):
    invalid = text_call("Shamet's shot isn't the story here. He made 22 of 25.")
    replies, _ = await ask(runtime, [text_call(GOOD), invalid, invalid], QUESTION, "and Shamet?")
    assert "Shamet" in replies[1] and "7 of 7" in replies[1] and "too few" in replies[1]


async def test_a_failed_correction_never_publishes_an_echo(runtime):
    replies, requests = await ask(runtime, [text_call(GOOD)] * 4, QUESTION, "you sure?")
    assert replies[0] == GOOD and replies[1] != GOOD
    assert "18 of 32" in replies[1]
    assert len(requests) <= 3


async def test_repeated_drafts_cannot_replay_the_fallback(runtime):
    calls = [text_call("Brunson is 3 of 50 late.")] * 6
    (first, second), _ = await ask(runtime, calls, QUESTION, "are you sure")
    assert "18 of 32" in first
    assert second != first and "clutch" in second and "8 games" in second


async def test_the_same_percentages_are_not_repeated_in_the_next_reply(runtime):
    first = "Teams hit 100.0% against us late, up from 57.1% last season."
    second = "It's the defense, and I can't see who is getting beaten."
    replies, requests = await ask(
        runtime, [text_call(first), text_call(first), text_call(second)], QUESTION, "who's that on"
    )
    assert replies == [first, second]
    assert "already gave" in requests[2]["messages"][-1]["content"]
