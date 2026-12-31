"""What the writer may say without a checked figure, through streaming HTTP and saved replies."""

import pytest
from app.conversation.writer import ATTEMPTS
from app.tests.support.chat_client import (
    client_for,
    exchange,
    packet,
    plan,
    plan_call,
    runtime,
    state,
    text_call,
    token,
)

__all__ = ["runtime"]

REPLACEMENT = "I cannot verify that claim."
QUESTION = "What exactly is a fast break?"


async def reply_to(runtime, draft, question=QUESTION, calculation=None):
    """The fan's reply when the model writes this draft, then a safe rewrite."""
    planned = [plan_call(calculation)] if calculation else []
    fragments = {
        "steps": [
            *({"data": packet(draft[i : i + 3])} for i in range(0, len(draft), 3)),
            {"data": packet(finish="stop")},
            {"data": "[DONE]"},
        ]
    }
    await plan(runtime, [*planned, fragments, text_call(REPLACEMENT)])
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), question)
    return reply, (await state(runtime))["requests"]


async def test_basketball_talk_is_published_word_for_word(runtime):
    for prose in (
        "Let 'em cook. The bench is fun. Hart is a menace.",
        "\u2018Melo was a bucket.",
        "The 2025-2026 Knicks were fun.",
        "For 2025-26, I like the Knicks' chances.",
        "What if Brunson scored fifty?",
        "He's a top-five point guard, easy.",
        "If OG roams, the Knicks give up the catch-and-shoot three from that spot.",
        "Give me two-way wings, 1-on-1 creation, and 3-and-D support.",
        "Run a 2-for-1 at the end of the 4th.",
        "Compare points allowed per 100 possessions.",
        "I have two concerns: spacing and defense.",
        'So if your bar is "top-five guy who does everything," yeah, he is not that.',
        'I cannot answer a "who won tonight" question without live news.',
        "No, the Knicks are well above .500 this year. That is a winning record.",
    ):
        reply, requests = await reply_to(runtime, prose)
        assert reply == prose
        assert len(requests) == 1, prose


async def test_an_unchecked_claim_is_never_shown_and_the_rewrite_names_the_problem(runtime):
    for unsupported, problem in (
        ("Brunson scored 999 points.", "999"),
        ("If he's healthy \u2014 and Brunson scored 40 last time \u2014 we win.", "40"),
        ("They played a 2-man game and gave up 108 points.", "108"),
        ("The final score in 2026-27 was 112-98.", "112-98"),
        ("They shot 48.0% from the field.", "48.0"),
        ("The Knicks allow 0.500 points per game.", "0.500"),
        ("Brunson told reporters, \u201cWe are winning the whole thing this year.\u201d", "quoted"),
        ('Thibs said, "We need way more effort from everybody tonight."', "quoted"),
        ("<\uff5cDSML\uff5c calls>\nI need the game date.", "what the fan should read"),
        ("<tool_call>\nprivate arguments\n</tool_call>", "what the fan should read"),
        ('{"queries": []}', "what the fan should read"),
    ):
        reply, requests = await reply_to(runtime, unsupported)
        assert reply == REPLACEMENT, unsupported
        assert len(requests) == 2
        draft, correction = requests[1]["messages"][-2:]
        assert (draft["role"], draft["content"]) == ("assistant", unsupported)
        assert problem in correction["content"], correction


async def test_only_the_bad_sentence_is_lost_when_every_draft_fails(runtime):
    await plan(
        runtime,
        [
            text_call("I love the spacing. Brunson dropped 40."),
            *[text_call("Towns grabbed 31 rebounds.")] * (ATTEMPTS - 1),
        ],
    )
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), QUESTION)
    assert reply == "I love the spacing."
    assert len((await state(runtime))["requests"]) == ATTEMPTS


def case_of(draft, reason, **case):
    return pytest.param(draft, case, id=reason.replace(" ", "-"))


BRUNSON = {
    "queries": [
        {
            "id": "a",
            "rows": "player_games",
            "where": ["player=='Brunson'", "date=='2026-01-01'"],
            "select": {"points": "sum(points)"},
        }
    ]
}


@pytest.mark.parametrize(
    ("draft", "case"),
    [
        case_of("Brunson dropped forty on Boston.", "spelled-out figure"),
        case_of("They shoot .480 from the field.", "percentage without a leading zero"),
        case_of('Brunson said "trade me".', "quote under twelve letters"),
        case_of("Brunson said 'I demand a trade immediately'.", "quote in single marks"),
        case_of(
            "Yes, Brunson scored 999 points.",
            "false figure repeated from the fan",
            question="Brunson scored 999 points. Is that right?",
        ),
        case_of(
            "Towns scored 20 points.",
            "checked figure given to another player",
            question="How many did Brunson score on January 1?",
            calculation=BRUNSON,
        ),
    ],
)
async def test_unchecked_claims_never_get_through(runtime, draft, case):
    reply, _ = await reply_to(runtime, draft, **case)
    assert draft not in reply


@pytest.mark.parametrize(
    ("draft", "case"),
    [
        case_of("I would show a 2-3 zone.", "zone name taken for a score"),
        case_of("Those '90s Knicks were nasty.", "decade taken for a figure"),
        case_of(
            "Compare 2026\u201327 with last year.", "season with an en dash taken for a figure"
        ),
    ],
)
async def test_basketball_talk_is_kept(runtime, draft, case):
    reply, _ = await reply_to(runtime, draft, **case)
    assert reply == draft
