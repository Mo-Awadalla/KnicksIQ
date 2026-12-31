"""How a game went, worked out from its plays by code, through the real HTTP app."""

from datetime import date

from app.conversation.writer import ATTEMPTS
from app.models.game import Game
from app.models.game_event import GameEvent
from app.models.player import Player
from app.tests.support.chat_client import (
    client_for,
    exchange,
    plan,
    plan_call,
    runtime,
    state,
    text_call,
    token,
)
from app.tests.support.player_archive import add_team_boxes
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

__all__ = ["runtime"]

# Boston scores nine straight, then Brunson brings the Knicks back and wins it at the end.
SCORES = [
    (1, "10:00", "BOS", 0, 3),
    (1, "05:00", "BOS", 0, 6),
    (1, "01:00", "BOS", 0, 9),
    (2, "06:00", "NYK", 3, 9),
    (3, "06:00", "NYK", 6, 9),
    (4, "05:00", "NYK", 9, 9),
    (4, "01:00", "BOS", 9, 12),
    (4, "00:40", "NYK", 12, 12),
    (4, "00:10", "NYK", 15, 12),
]


async def comeback(url: str) -> None:
    engine = create_async_engine(url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            first = (await db.scalars(select(Game).where(Game.nba_game_id == "analytics-1"))).one()
            brunson = (
                await db.scalars(select(Player).where(Player.full_name == "Jalen Brunson"))
            ).one()
            game = Game(
                release_id=first.release_id,
                nba_game_id="comeback",
                season=first.season,
                game_date=date(2026, 3, 2),
                home_team_id="NYK",
                away_team_id="BOS",
                home_score=15,
                away_score=12,
                status="final",
                season_type="regular",
            )
            db.add(game)
            await db.flush()
            for number, (quarter, clock, team, us, them) in enumerate(SCORES, 1):
                db.add(
                    GameEvent(
                        game_id=game.id,
                        sequence=number,
                        period=quarter,
                        clock=clock,
                        team_id=team,
                        player_id=brunson.id if team == "NYK" else None,
                        event_type="made_shot",
                        description="25' 3PT Jump Shot",
                        shot_type="3pt",
                        shot_result="made",
                        shot_distance_ft=25,
                        home_score=us,
                        away_score=them,
                    )
                )
            await add_team_boxes(db)
    finally:
        await engine.dispose()


def told(*where, part="game"):
    return {
        "want": "how the game went",
        "queries": [
            {
                "id": "a",
                "rows": "team_games",
                "where": list(where),
                "select": {"date": "date"},
                "order": ["-date"],
                "limit": 1,
            }
        ],
        "story": part,
    }


async def test_a_game_story_comes_from_its_plays_and_a_false_score_is_sent_back(runtime):
    await comeback(runtime.url)
    true = "Down 9-0 early, the Knicks came back and Brunson won it 15-12 with 0:10 left."
    await plan(
        runtime,
        [
            plan_call(told("opponent=='BOS'")),
            text_call("The Knicks led 14-3 at the half and cruised, 15-12."),
            text_call(true),
        ],
    )
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), "What happened in the Boston game?")
    assert reply == true
    account = (await state(runtime))["requests"][0]["messages"][0]["content"]
    for line in (
        "Final: Knicks won 15-12",
        "Celtics up 9-0 at the end of it",
        "Biggest Knicks deficit: 9 (0-9), 1:00 left in the 1st",
        "Knicks 9 straight (9-0), from 6:00 left in the 2nd",
        "Last tie: tied 12-12, 0:40 left in the 4th",
        "Knicks led for good from 0:10 left in the 4th: Jalen Brunson 25-foot three",
        "the 4th: Knicks Jalen Brunson 9",
        "0:40 left in the 4th tied 12-12",
        "0:10 Knicks, 25' 3PT Jump Shot",
    ):
        assert line in account


async def test_a_hand_made_play_search_is_sent_back_for_an_exact_count(runtime):
    await comeback(runtime.url)
    search = {
        "want": "who tied it",
        "queries": [
            {
                "id": "b",
                "rows": "plays",
                "where": ["date=='2026-03-02'", "lead==0"],
                "select": {"player": "player", "clock": "clock"},
                "order": ["-clock"],
                "limit": 1,
            }
        ],
    }
    await plan(
        runtime,
        [
            plan_call(told("opponent=='BOS'")),
            text_call("The Knicks won it 15-12."),
            plan_call(search),
            plan_call(told("opponent=='BOS'") | {"exact": [{"about": "ties"}]}),
            text_call("Brunson, with 0:10 left."),
        ],
    )
    async with client_for(runtime) as client:
        headers = token()
        _, revision = await exchange(client, headers, "What happened in the Boston game?")
        reply, _ = await exchange(client, headers, "Who broke the last tie?", revision)
    assert reply == "Brunson, with 0:10 left."
    seen = await state(runtime)
    assert len(seen["plan_requests"]) == 3
    assert '"exact"' in seen["plan_requests"][2]["messages"][-1]["content"]
    account = seen["requests"][1]["messages"][0]["content"]
    assert "Jalen Brunson broke the last tie with a 25-foot three with 0:10 left" in account
    assert "Last tie: tied 12-12" in account


async def test_a_game_without_plays_is_not_given_a_story(runtime):
    await plan(
        runtime,
        [
            plan_call(told("date=='2026-01-03'")),
            text_call("The Knicks won 113-100, but I don't have the plays to say how."),
        ],
    )
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), "When did we pull away on January 3?")
    assert reply.startswith("The Knicks won 113-100")
    account = (await state(runtime))["requests"][0]["messages"][0]["content"]
    assert "This game has no play-by-play" in account
    assert "unanswered points" not in account


async def test_code_counts_what_he_asked_and_the_writer_gets_it_first(runtime):
    await comeback(runtime.url)
    asked = [
        (
            "Who scored on our big run?",
            {"about": "run", "team": "us"},
            "The Knicks scored 9 straight from 6:00 left in the 2nd to 5:00 left in the 4th, going "
            "from 9-0 Celtics to 9-9. Jalen Brunson scored all 9. He started it with a 25-foot "
            "three and finished it with a 25-foot three.",
        ),
        (
            "How many times was it tied in the 4th?",
            {"about": "ties", "quarters": [4]},
            "It was tied twice in the 4th: 9-9 with 5:00 left (Jalen Brunson three) and "
            "12-12 with 0:40 left (Jalen Brunson three). Jalen Brunson broke the last tie "
            "with a 25-foot three with 0:10 left, 15-12 Knicks, and it was never tied again.",
        ),
        (
            "Who scored after it was 9 all?",
            {"about": "scorers", "after_score": "9-9"},
            "From 9-9 with 5:00 left in the 4th to the end, the Knicks outscored the Celtics 6-3. "
            "For the Knicks: Jalen Brunson 6. For the Celtics: 3 points not credited to a player.",
        ),
        (
            "Did we miss any foul shots late?",
            {"about": "free_throws", "quarters": [4], "after": "1:00"},
            "In the last minute of the 4th, neither team shot a free throw.",
        ),
    ]
    await plan(
        runtime,
        [
            call
            for _, exact, _ in asked
            for call in (
                plan_call(told("opponent=='BOS'") | {"exact": [exact]}),
                text_call("The Knicks won 15-12."),
            )
        ],
    )
    async with client_for(runtime) as client:
        headers, revision = token(), 0
        for question, _, _ in asked:
            _, revision = await exchange(client, headers, question, revision)
    briefs = [sent["messages"][0]["content"] for sent in (await state(runtime))["requests"]]
    for brief, (_, _, answer) in zip(briefs, asked, strict=True):
        assert answer in brief
        assert "Final: Knicks won 15-12" in brief


async def test_the_counted_answer_goes_out_when_no_draft_holds_up(runtime):
    await comeback(runtime.url)
    ties = {"about": "ties", "quarters": [4], "team": "them"}
    await plan(
        runtime,
        [
            plan_call(told("opponent=='BOS'") | {"exact": [ties]}),
            *[text_call("Boston tied it 41 times.") for _ in range(ATTEMPTS)],
        ],
    )
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), "How often did Boston tie it in the 4th?")
    assert reply == "The Celtics never tied it in the 4th."


async def test_a_score_the_game_never_reached_leaves_only_the_story(runtime):
    await comeback(runtime.url)
    never = {"about": "scorers", "after_score": "40-38"}
    await plan(
        runtime,
        [
            plan_call(told("opponent=='BOS'") | {"exact": [never]}),
            text_call("It was never 40-38. The Knicks won 15-12."),
        ],
    )
    async with client_for(runtime) as client:
        reply, _ = await exchange(client, token(), "Who scored after it was 40-38 vs Boston?")
    assert reply.endswith("The Knicks won 15-12.")
    brief = (await state(runtime))["requests"][0]["messages"][0]["content"]
    assert "Exact answers" not in brief and "Final: Knicks won 15-12" in brief
