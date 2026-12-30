"""How a game went, worked out from its plays by code, through the real HTTP app."""

from datetime import date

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


async def test_a_play_search_over_one_game_still_gets_the_whole_account(runtime):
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
            text_call("Brunson, with 0:10 left."),
        ],
    )
    async with client_for(runtime) as client:
        headers = token()
        _, revision = await exchange(client, headers, "What happened in the Boston game?")
        reply, _ = await exchange(client, headers, "Who broke the last tie?", revision)
    assert reply == "Brunson, with 0:10 left."
    seen = await state(runtime)
    assert len(seen["plan_requests"]) == 2
    account = seen["requests"][1]["messages"][0]["content"]
    assert "Last tie: tied 12-12" in account
    assert "Knicks led for good from 0:10 left in the 4th: Jalen Brunson" in account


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
