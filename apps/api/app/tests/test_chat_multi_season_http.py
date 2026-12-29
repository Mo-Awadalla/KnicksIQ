import asyncio
from datetime import UTC, date, datetime

import httpx
from app.models.box_score import PlayerGameStat
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.models.player import Player
from app.services.releases import activate_release
from app.tests.support.chat_client import packet, plan, release, runtime, state, text_call, token
from app.tests.test_chat_fan_journeys import exchange, seed
from app.tests.test_chat_population_http import lookup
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


async def test_turn_pins_its_evidence_during_cutover_but_next_turn_sees_new_games(runtime):
    await add_current_year(runtime.url)
    question = "What is Brunson averaging in points this season?"
    request = lookup(question, 0)
    request["steps"].insert(0, {"gate": "cutover"})
    finish = {"steps": [{"lookup_refs": True}, {"data": packet(finish="stop")}, {"data": "[DONE]"}]}
    await plan(runtime, [request, finish])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=20
    ) as client:
        headers = token()
        async with asyncio.TaskGroup() as group:
            reply = group.create_task(exchange(client, headers, "Is Brunson washed?", 0))
            try:
                async with asyncio.timeout(10):
                    while not (await state(runtime))["active"]:
                        await asyncio.sleep(0.01)
                await promote_next_season(runtime.url)
            finally:
                await release(runtime, "cutover")
        first, revision = reply.result()
        assert "34.0" in first and "2026-27" in first and "35.0" not in first, first
        second, _ = await exchange(client, headers, question, revision)
        assert "35.0" in second and "2027-28" in second and "34.0" not in second, second


async def test_opinions_switch_to_the_newly_published_release_without_a_restart(runtime):
    await add_current_year(runtime.url)
    first = "Brunson is averaging 34.0 points."
    second = "Brunson is averaging 35.0 points in 2027-28."
    await plan(runtime, [text_call(first), text_call(first), text_call(second)])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=20
    ) as client:
        question = "is Brunson washed?"
        assert (await exchange(client, token(), question, 0))[0] == first
        await promote_next_season(runtime.url)
        assert (await exchange(client, token(), question, 0))[0] == second


async def test_published_season_selects_the_scope_not_just_a_label(runtime):
    await add_current_year(runtime.url)
    conversations = [
        [
            ("How has our offense changed since the championship?", ("can't verify", "title")),
        ],
        [
            ("What are the latest Knicks results?", ("2026-11-03", "BOS", "101", "97")),
            ("When was the last Knicks game?", ("2026-11-03", "BOS", "101", "97")),
            ("What happened on the last play of that game?", ("play-by-play", "2026-11-03")),
        ],
        [
            ("What season are you using?", ("2026-27", "2026-11-03", "2025-26")),
            ("How many games have the Knicks played this year?", ("1 game", "2026-27")),
        ],
        [
            ("What is Brunson averaging in points this season?", ("34.0", "2026-27")),
            ("And last season?", ("25.0", "2025-26")),
            ("How many total points did he score?", ("50", "2025-26")),
            ("What about this season?", ("34", "2026-27")),
        ],
        [
            ("How many points did Brunson score on January 1, 2026?", ("20", "2026-01-01")),
            ("What was the final score of that game?", ("111", "100")),
        ],
        [
            ("What was the Knicks record in 2025–26?", ("3 wins", "2025-26")),
            ("And this year?", ("1 win", "2026-27")),
        ],
        [
            ("What is the Knicks record this season?", ("1 win", "2026-27")),
            ("What about last year?", ("3 wins", "2025-26")),
        ],
        [
            ("What was Brunson’s scoring average in 2025-26?", ("25.0", "2025-26")),
            ("How many points did Brunson have on November 3, 2026?", ("34", "2026-11-03")),
        ],
    ]
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        failures = []
        for sequence in conversations:
            headers, rev = token(), 0
            for question, expected in sequence:
                text, rev = await exchange(client, headers, question, rev)
                if not all(term in text for term in expected):
                    failures.append((question, expected, text))
        for season in ("2024-25", "2027-28"):
            text, _ = await exchange(
                client, token(), f"How many points did Brunson average in {season}?", 0
            )
            assert (
                season in text and "35.0" not in text and "34.0" not in text and "25.0" not in text
            ), text
        assert not failures, failures


async def test_recent_form_explains_change_using_adjacent_regular_windows(runtime):
    await seed(runtime)
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        result, _ = await exchange(client, token(), "What’s going wrong with the Knicks lately?", 0)
        assert all(s in result for s in ("2026-02-24", "120.0", "95.0", "5 losses")), result
        assert "2026-02-27" not in result
