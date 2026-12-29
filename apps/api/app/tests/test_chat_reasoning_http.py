"""A real shooting change isn't evidence of its cause. Check the saved and replayed answer."""

import json

import httpx
import pytest
from app.tests.support.chat_client import packet, plan, runtime, state, text_call, token
from app.tests.support.clutch_plays import clutch_plays
from app.tests.support.two_seasons import two_seasons
from app.tests.test_chat_fan_journeys import exchange

__all__ = ["runtime"]

WING = "What do you make of Hart this year?"
SHOOTING = "Hart is at 20.0% from three, down from 40.0% last season."
LATE = "Is Brunson fading in crunch time?"
COUNTS = "Brunson is 10 of 24 in the clutch after 14 of 18 last season."


@pytest.fixture
async def chat(runtime):
    await two_seasons(runtime.url)
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=20
    ) as client:

        async def ask(question, *responses):
            await plan(runtime, [text_call(s) if isinstance(s, str) else s for s in responses])
            reply, _ = await exchange(client, token(), question, 0)
            assert len((await state(runtime))["requests"]) == len(responses), reply
            return reply

        yield ask


async def test_rejected_takes_keep_the_relevant_measure_and_its_limits(chat):
    for question, name, figure, limit in (
        ("Do Hart's rebounds make him the answer on defense?", "Hart", "7.0 rebounds", "defense"),
        ("Would you trust Bridges for his passing?", "Bridges", "2.0 assists", "passes"),
        ("Is Hart getting too many minutes?", "Hart", "31.0 minutes", "minutes"),
    ):
        rejected = "His role has definitely changed."
        reply = await chat(question, rejected, rejected)
        assert name in reply and figure in reply and limit in reply.lower(), reply
        assert "points per game" not in reply and "definitely changed" not in reply, reply


async def test_statistical_evidence_is_not_tracking_or_a_diagnosis(chat):
    recommendation = "I'd keep him in the rotation and see how he handles a switch."
    for claim in (
        "His rebounds prove he's protecting the rim.",
        "His plus-minus proves he's a great defender.",
        "Those assists prove he makes the right read every possession.",
        "I'd play him because his minutes prove he's healthy.",
    ):
        assert await chat(WING, claim, recommendation) == recommendation
    for allowed in (
        "His rebounds don't prove he's protecting the rim.",
        "If he's protecting the rim, I'd give him more minutes.",
        "I'd look at the film before blaming his defense.",
    ):
        assert await chat(WING, allowed) == allowed


async def test_a_repeated_premise_cannot_become_a_checked_claim(chat):
    question = "Hart scored 63 points last night. Would you start him?"
    advice = "I'd start him if I needed someone to attack the glass."
    reply = await chat(question, "Hart scored 63 points last night, so I'd start him.", advice)
    assert "63" not in reply and advice in reply, reply


async def test_a_rewrite_cannot_turn_shooting_or_minutes_into_an_explanation(chat):
    for draft, rewrite in (
        ("His role hasn't changed.", "It's his shot that's off, not his role."),
        ("The data shows fewer touches.", "His touches have dried up."),
        ("His mid-range efficiency held up.", "He's getting more late-clock shots."),
        ("Defenders are sagging off him.", "Teams leave Hart wide open now."),
        ("He's missing clean looks.", "The shot quality is the same."),
        ("It's entirely the shooters' fault.", "A drop that steep is on the shooters."),
        ("I can't see his role, but he's getting easier shots.", "He's taking tougher looks."),
        ("He's getting clean looks.", "His looks haven't changed."),
        ("It's fatigue.", "Fatigue is why his shot is off."),
    ):
        assert await chat(WING, f"{SHOOTING} {draft}", f"{SHOOTING} {rewrite}") == SHOOTING


async def test_proposing_a_change_does_not_verify_its_premise(chat):
    for reason in (
        "I'd put Hart on the ball since defenders tend to help off Hart.",
        "I would send Hart to the rim because he's getting easier looks now.",
    ):
        assert await chat(WING, reason, SHOOTING) == SHOOTING

    for idea in (
        "I'd have Hart cut if his defender helps off him.",
        "I'd try a cut because his defender might be helping off him.",
        "I would start Hart because he's still grabbing 7.0 rebounds a game.",
    ):
        assert await chat(WING, idea) == idea


async def test_inferences_from_individual_numbers_need_evidence_of_the_cause(chat):
    for explanation in (
        "His 7.0 rebounds a game show the defense and hustle are there.",
        "His fall to 8.0 points a game is part of why we're 1-7 in close games.",
    ):
        review = json.dumps({"claims": [], "unseen": [explanation]})
        assert await chat(WING, explanation, review, SHOOTING) == SHOOTING

    opinion = "His 7.0 rebounds a game are why I'd still play him."
    assert await chat(WING, opinion) == opinion


async def test_a_read_is_not_a_claim_of_observed_coverage_or_blame(chat):
    for text in (
        "Hart still plays 31.0 minutes a game. I can't tell if his role changed.",
        "I’d put some of it on the shooters. I can't see whether the looks are the same.",
        "My guess is defenses are sagging off him, but I can't tell from his percentage.",
        "If teams give him open looks, I'd tell him to shoot.",
        "The dip in his outside shooting hurts. That's not proof his role has changed.",
        "It's his shot I'd worry about. The attempts don't tell us about shot quality.",
        "Hart took 5.0 threes a game last season. He's still taking 5.0 a game.",
        "He's taking the same number of threes a game. His percentage dipped.",
        "Maybe his role changed. Defenders might be sagging off him.",
        "I'd try to give him more touches. We can't tell if his touches have dropped.",
        "The point is to get him a clean look before he has to put it on the floor.",
        "If the guard gets beaten off the dribble, the big can step up.",
        "Whether the looks are the same, I can't tell.",
        "I can't prove fatigue is the cause.",
        "I'm confident his shot is off, not that fatigue is the cause.",
        "I don't think he's running out of gas. He might be getting tougher shots.",
    ):
        assert await chat(WING, text) == text


async def test_a_streamed_aside_cannot_invent_the_defensive_response(chat):
    opening = "A fast break attacks before the defense gets set."
    fix = "If a defender backs off Hart, he can pull up."
    answer = await chat(
        "What exactly is a fast break?",
        f"{opening} Hart's the guy defenses are sagging off now.",
        fix,
    )
    assert answer == f"{opening} {fix}"


async def test_clutch_attempts_dont_measure_frequency_looks_or_fatigue(runtime, chat):
    await clutch_plays(runtime.url)
    for unsupported in (
        "He's still getting up his usual volume of shots.",
        "His accuracy dropped and the attempts didn't.",
        "The attempts say the looks are still there.",
        "His trips to the line have held steady.",
        "I can't see his legs, but he's getting there as often.",
        "He's taking fewer shots per possession.",
        "His legs are gone.",
        "Brunson hit 7 of 7 late.",
        "Brunson went a perfect 10 of 24.",
        "Shamet is automatic despite the small sample.",
        "Shamet hit 7 of 7, so he's automatic.",
        "Shamet is 7 of 7, but he's clearly a clutch killer.",
        "Hart made 1 of 2 field goal attempts.",
        "Hart made 1 of 2 shots.",
        "Brunson's shot volume has declined.",
    ):
        draft = f"{COUNTS} {unsupported}"
        assert await chat(LATE, draft, draft) == COUNTS


async def test_clutch_counts_and_the_limits_of_those_counts_survive(runtime, chat):
    await clutch_plays(runtime.url)
    for text in (
        COUNTS,
        "Brunson made 10 of 24 shots. His accuracy is down.",
        "Shamet hit 7 of 7 clutch shots. That's too few to judge.",
        "Shamet went a perfect 7 of 7 from the field. It's a tiny sample.",
        "Hart went 1 of 2 at the line and Brunson went 10 of 24 from the field.",
        "I can't tell if his attempts dropped or whether his role changed.",
        "I wouldn't rule out tired legs. The attempts don't tell us how often he gets there.",
        "The misses might be fatigue, but we can't see his shot quality.",
        "His accuracy is down, not proof he's getting fewer looks.",
        "The Knicks are 18 of 32, with Brunson at 10 of 24.",
        "I can't say if he's getting to the line as often.",
        "I can't tell how good his looks were.",
    ):
        assert await chat(LATE, text) == text


def extraction(quote, **overrides):
    claim = {
        "quote": quote,
        "who": "Mikal Bridges",
        "stat": "points",
        "season": "now",
        "relation": "highest",
        "than": "everyone",
        "except": [],
        **overrides,
    }
    return json.dumps({"claims": [claim]})


async def test_an_observed_rate_cannot_prove_positioning_or_coaching_intent(chat):
    for claim in (
        "That's a guy standing in the corner more.",
        "His minutes show the coaching staff still trusts him.",
        "The rise in attempts means defenses are daring him to shoot.",
        "He's getting fewer catch-and-shoot looks and more late-clock ones.",
        "The wings get a lot of catch-and-shoot looks.",
    ):
        extraction = json.dumps({"claims": [], "unseen": [claim]})
        answer = await chat(WING, f"{SHOOTING} {claim}", extraction, SHOOTING)
        assert answer == SHOOTING


async def test_a_check_cannot_veto_an_opinion_or_a_different_sentence(chat):
    preference = "Hart is more useful in the corner."
    answer = f"{SHOOTING} {preference}"
    verdict = json.dumps({"claims": [], "unseen": ["the corner is his", SHOOTING]})
    assert await chat(WING, answer, verdict) == answer
    for proposal in (
        "I'd have Hart start in the corner, then cut behind his man.",
        "If defenders are daring him to shoot, have him set a screen for Brunson.",
        "I'd use Hart as the screener, so his defender has to leave the corner.",
    ):
        assert await chat(WING, proposal) == proposal


async def test_one_players_slump_is_not_a_team_wide_decline(chat):
    wrong = "Our shooting is down across the board."
    assert await chat(WING, wrong, SHOOTING) == SHOOTING
    comparison = "Hart's shooting is down, but Shamet's is up."
    assert await chat(WING, comparison) == comparison


async def test_guarding_an_unnamed_opponent_does_not_rank_the_knicks(chat):
    for idea in (
        "I'd go after Herb Jones to throw at the other team's best scorer.",
        "I'd put Hart on their best rebounder.",
        "I'd blitz and force the ball out of the other team's best scorer's hands.",
    ):
        assert await chat(WING, idea) == idea

    claim = "Bridges leads the team in scoring, so I'd have Hart guard their best scorer."
    assert await chat(WING, claim, '{"claims":[]}', SHOOTING) == SHOOTING


async def test_cutting_a_claim_also_cuts_a_condition_that_depends_on_it(chat):
    advice = "I'd keep Hart in the rotation."
    wrong = "His shooting will rebound to 80.0%. If it doesn't, then I'd trade him."
    draft = f"{advice} {wrong}"
    assert await chat(WING, draft, draft) == advice


async def test_a_missing_or_uncheckable_extraction_cannot_clear_a_ranking(chat):
    claim = "Bridges leads the Knicks in scoring."
    draft = f"{SHOOTING} {claim}"
    for raw in (
        "not JSON",
        '{"claims": [null]}',
        '{"claims": []}',
        '{"claims": [{"quote": ""}]}',
        extraction(claim, stat=["points"]),
        extraction(claim, stat="usage"),
        extraction(claim, season="playoffs"),
        extraction(claim, than=["Josh Hart", "Unknown Wing"]),
        extraction(claim, who="Jalen Brunson"),
        extraction(claim, than=["Josh Hart"]),
        extraction(claim, stat="minutes", relation="lowest"),
        extraction("leads", who="Jalen Brunson"),
        extraction("leads the Knicks in scoring", who="Jalen Brunson"),
        extraction(claim, **{"except": ["Jalen Brunson", "Landry Shamet"]}),
        extraction("Brunson leads in scoring.", who="Jalen Brunson"),
    ):
        assert await chat(WING, draft, raw, draft, raw) == SHOOTING


async def test_an_unfinished_check_is_not_proof_even_with_a_json_object(chat):
    claim = "Brunson leads the Knicks in scoring."
    raw = extraction(claim, who="Jalen Brunson")
    partial = {
        "steps": [{"data": packet(raw)}, {"data": packet(finish="length")}, {"data": "[DONE]"}]
    }
    assert await chat(WING, claim, partial, SHOOTING) == SHOOTING


async def test_a_valid_comparison_about_another_player_or_stat_is_not_proof(chat):
    claim = "Hart scores more points than Brunson."
    for raw in (
        extraction(claim, who="Jalen Brunson", than=["Josh Hart"], relation="above"),
        extraction(claim, who="Josh Hart", than=["Jalen Brunson"], relation="below"),
        extraction(
            claim, who="Josh Hart", than=["Jalen Brunson"], relation="above", stat="rebounds"
        ),
    ):
        assert await chat(WING, claim, raw, SHOOTING) == SHOOTING


async def test_strict_comparisons_need_an_advantage_and_a_measured_field(chat):
    for claim, fields in (
        (
            "Bridges has more assists than Hart.",
            dict(stat="assists", relation="above", than=["Josh Hart"]),
        ),
        (
            "We have a winning road record.",
            dict(who="team", stat="road_record", relation="above", than=".500"),
        ),
        ("Hart is second in scoring.", {"who": "Josh Hart", "except": ["Jalen Brunson"]}),
        (
            "Hart is second in rebounding.",
            {"who": "Josh Hart", "stat": "rebounds", "except": ["Jalen Brunson"]},
        ),
    ):
        assert await chat(WING, claim, extraction(claim, **fields), SHOOTING) == SHOOTING


async def test_a_checked_ranking_or_preference_keeps_its_reason(chat):
    for text, fields in (
        ("Brunson leads the team in scoring.", {"who": "Jalen Brunson"}),
        ("Shamet is second in scoring.", {"who": "Landry Shamet", "except": ["Jalen Brunson"]}),
        ("Bridges scores more points than Hart.", {"relation": "above", "than": ["Josh Hart"]}),
        (
            "We have a losing record.",
            {"who": "team", "stat": "record", "relation": "below", "than": ".500"},
        ),
    ):
        assert await chat(WING, text, extraction(text, **fields)) == text
    opinion = "Hart would be my first choice. He's the best fit for me."
    assert await chat(WING, opinion) == opinion
    fact = "Brunson leads the team in scoring."
    mixed = f"{fact} {opinion}"
    assert await chat(WING, mixed, extraction(fact, who="Jalen Brunson")) == mixed
    for text in (
        "Hart is scoring fewer points than last season.",
        "I can't tell who leads the league in scoring.",
        "Shamet is shooting better from three than last season.",
        "My second choice would be Hart for his rebounding.",
    ):
        assert await chat(WING, text) == text
