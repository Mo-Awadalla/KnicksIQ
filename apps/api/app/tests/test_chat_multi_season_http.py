"""A published release replaces the last one between turns, never inside one."""

import asyncio
from datetime import UTC, date, datetime

from app.models.box_score import PlayerGameStat
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.models.player import Player
from app.services.releases import activate_release
from app.tests.support.chat_client import (
    client_for,
    exchange,
    generating,
    plan,
    plan_call,
    release,
    runtime,
    state,
    text_call,
    token,
)
from app.tests.support.player_archive import add_team_boxes
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

__all__ = ["runtime"]


async def add_current_year(url):
    engine = create_async_engine(url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            previous = (
                await db.scalars(select(DatasetRelease).where(DatasetRelease.status == "active"))
            ).one()
            previous.status = "superseded"
            await db.flush()
            player = (
                await db.scalars(select(Player).where(Player.full_name == "Jalen Brunson"))
            ).one()
            for i, season in enumerate(["2026-27", "2027-28"]):
                release = DatasetRelease(
                    version=f"new-{season}",
                    season=season,
                    source="test",
                    manifest_sha256=str(i + 1) * 64,
                    validation_passed=True,
                    status="staged" if i else "active",
                    activated_at=None if i else datetime.now(UTC),
                )
                db.add(release)
                await db.flush()
                game = Game(
                    release_id=release.id,
                    nba_game_id=f"new-{i}",
                    season=season,
                    game_date=date(2026 + i, 11, 3),
                    home_team_id="NYK",
                    away_team_id="BOS",
                    home_score=101,
                    away_score=97,
                    status="final",
                    season_type="regular",
                    source_name="test",
                    source_game_id=f"new-{i}",
                )
                db.add(game)
                await db.flush()
                db.add(
                    PlayerGameStat(
                        release_id=release.id,
                        game_id=game.id,
                        team_id="NYK",
                        player_id=player.id,
                        minutes=33,
                        points=34 + i,
                        assists=9,
                    )
                )
            await add_team_boxes(db)
    finally:
        await engine.dispose()


async def promote_next_season(url):
    engine = create_async_engine(url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            staged = await db.scalar(
                select(DatasetRelease).where(DatasetRelease.version == "new-2027-28")
            )
            assert staged
            await activate_release(db, staged)
    finally:
        await engine.dispose()


SCORING = {
    "queries": [
        {
            "id": "a",
            "rows": "player_games",
            "where": ["player=='Brunson'"],
            "select": {"points": "avg(points)"},
        }
    ]
}
DRAFT = "Brunson averages {a.points}."


async def test_turn_pins_its_evidence_during_cutover_but_next_turn_sees_new_games(runtime):
    await add_current_year(runtime.url)
    await plan(
        runtime,
        [plan_call(SCORING, "cutover"), plan_call(SCORING), text_call(DRAFT), text_call(DRAFT)],
    )
    question = "What is Brunson averaging this season?"
    async with client_for(runtime) as client:
        headers = token()
        async with asyncio.TaskGroup() as group:
            reply = group.create_task(exchange(client, headers, question))
            try:
                await generating(runtime, planners=1)
                await promote_next_season(runtime.url)
            finally:
                await release(runtime, "cutover")
        first, revision = reply.result()
        assert first == "Brunson averages 34.0."
        second, _ = await exchange(client, headers, question, revision)
        assert second == "Brunson averages 35.0."
    before, after = (r["messages"][0]["content"] for r in (await state(runtime))["requests"])
    assert "The 2026-27 data" in before and "2027-28" not in before
    assert "The 2027-28 data" in after


async def test_opinions_switch_to_the_newly_published_release_without_a_restart(runtime):
    await add_current_year(runtime.url)
    await plan(
        runtime,
        [
            text_call("Washed? He's at {s27.brunson.points} a night."),
            text_call("Washed? He's at {s28.brunson.points} a night."),
        ],
    )
    async with client_for(runtime) as client:
        question = "is Brunson washed?"
        assert (await exchange(client, token(), question))[0] == "Washed? He's at 34.0 a night."
        await promote_next_season(runtime.url)
        assert (await exchange(client, token(), question))[0] == "Washed? He's at 35.0 a night."
