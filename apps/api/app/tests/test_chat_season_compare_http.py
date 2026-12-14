"""Real HTTP and archive reads for season-over-season comparisons."""

from datetime import UTC, date, datetime

import httpx
from app.models.box_score import PlayerGameStat
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.models.player import Player
from app.tests.support.chat_client import current, message, runtime, settled, token, turn
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

__all__ = ["runtime"]


async def seed_comparison(url):
    engine = create_async_engine(url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            previous = await db.scalar(
                select(DatasetRelease).where(DatasetRelease.status == "active")
            )
            assert previous is not None
            previous.status = "superseded"
            previous.activated_at = datetime(2026, 7, 1, tzinfo=UTC)
            active = DatasetRelease(
                version="comparison-test",
                season="2026-27",
                source="test",
                manifest_sha256="b" * 64,
                validation_passed=True,
                status="active",
                activated_at=datetime(2026, 12, 1, tzinfo=UTC),
            )
            rookie = Player(nba_player_id=87654321, full_name="Brady Example", team_id="NYK")
            db.add_all([active, rookie])
            await db.flush()
            brunson = await db.scalar(select(Player).where(Player.full_name == "Jalen Brunson"))
            assert brunson is not None
            towns = await db.scalar(select(Player).where(Player.full_name == "Karl-Anthony Towns"))
            assert towns is not None
            for release, day, phase, status, away, points, assists, makes, attempts in (
                (previous, date(2026, 2, 1), "regular", "final", True, 40, 8, 2, 4),
                (active, date(2026, 10, 1), "regular", "final", False, 26, 6, 5, 7),
                (active, date(2026, 10, 2), "regular", "final", True, 36, 4, 1, 3),
                (active, date(2026, 10, 3), "regular", "scheduled", False, 77, 17, 9, 9),
                (active, date(2027, 4, 1), "playoffs", "final", False, 99, 10, 7, 7),
            ):
                game = Game(
                    release_id=release.id,
                    nba_game_id=f"comparison-{day}",
                    season=release.season,
                    game_date=day,
                    home_team_id="BOS" if away else "NYK",
                    away_team_id="NYK" if away else "BOS",
                    home_score=110,
                    away_score=100,
                    season_type=phase,
                    status=status,
                )
                db.add(game)
                await db.flush()
                db.add(
                    PlayerGameStat(
                        release_id=release.id,
                        game_id=game.id,
                        player_id=brunson.id,
                        team_id="NYK",
                        minutes=35,
                        points=points,
                        assists=assists,
                        three_pointers_made=makes,
                        three_pointers_attempted=attempts,
                    )
                )
                if day == date(2026, 10, 1):
                    db.add_all(
                        PlayerGameStat(
                            release_id=release.id,
                            game_id=game.id,
                            player_id=player.id,
                            team_id="NYK",
                            minutes=29,
                            points=points,
                        )
                        for player, points in ((rookie, 13), (towns, 24))
                    )
            await db.commit()
    finally:
        await engine.dispose()


async def test_comparison_publishes_scoped_rates_and_keeps_subject_for_followup(runtime):
    await seed_comparison(runtime.url)
    headers = token()
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=30
    ) as client:
        snapshot = settled(
            await turn(
                client,
                headers,
                message(
                    "Compare Brunson's assists per game and three-point percentage "
                    "in 2026-27 and 2025-26."
                ),
            )
        )
        reply = snapshot["exchanges"][-1]["reply"]
        assert reply["status"] == "complete", reply
        text = reply["text"]
        assert "2026-27" in text and "2025-26" in text and "regular season" in text, text
        assert "5.0 assists per game" in text and "2.7 assists per game" in text, text
        assert "60.0%" in text and "50.0%" in text, text
        assert "2 appearances" in text and "3 appearances" in text, text

        following = settled(
            await turn(
                client,
                headers,
                message(
                    "How is his scoring compared with last season?", revision=snapshot["revision"]
                ),
            )
        )
        reply = following["exchanges"][-1]["reply"]
        assert reply["status"] == "complete", reply
        text = reply["text"]
        assert "Jalen Brunson" in text and "2026-27" in text and "2025-26" in text, text
        assert "31.0 points per game" in text and "30.0 points per game" in text, text
        assert following == await current(client, headers)

        for question, expected in (
            (
                "Is Brunson better than last year?",
                ("31.0 points per game", "30.0 points per game", "small"),
            ),
            (
                "Compare Brunson's total points this season vs last season.",
                ("62 total points", "90 total points", "different"),
            ),
            (
                "Compare Brunson's home and away PPG this season vs last season.",
                (
                    "at home",
                    "away",
                    "26.0 points per game",
                    "36.0 points per game",
                    "40.0 points per game",
                ),
            ),
            (
                "Compare Brunson's PPG in his first two appearances this season vs last season.",
                ("first 2 appearances", "31.0 points per game", "25.0 points per game"),
            ),
            (
                "Compare Brunson's PPG this season vs the same number of appearances last season.",
                ("first 2 appearances", "31.0 points per game", "25.0 points per game"),
            ),
            (
                "Is Brunson scoring more than last season?",
                ("31.0 points per game", "30.0 points per game", "1.0 per game higher"),
            ),
            (
                "Compare Knicks record and win percentage this season vs last season.",
                ("1 win and 1 loss", "50.0%", "3 wins and 1 loss", "75.0%"),
            ),
            (
                "Are the Knicks scoring more than last season?",
                ("105.0 points per game", "109.0 points per game", "4.0 per game lower"),
            ),
            (
                "Compare PPG for Brunson and Towns this season vs last season.",
                (
                    "31.0 points per game",
                    "30.0 points per game",
                    "24.0 points per game",
                    "17.0 points per game",
                ),
            ),
        ):
            independent = settled(await turn(client, token(), message(question)))
            reply = independent["exchanges"][-1]["reply"]
            assert reply["status"] == "complete", (question, reply)
            assert all(value in reply["text"] for value in expected), (question, reply)

        no_previous = settled(
            await turn(
                client,
                token(),
                message("Compare Brady Example's PPG this season vs last season."),
            )
        )["exchanges"][-1]["reply"]
        assert no_previous["status"] == "complete", no_previous
        text = no_previous["text"]
        assert "No appearances" in text and "2025-26" in text, text
        assert "13.0 points per game" in text and "0.0 points" not in text, text

        unknown = settled(
            await turn(client, token(), message("Compare Brunson PPG in 2026-27 and 2019-20."))
        )["exchanges"][-1]["reply"]
        assert unknown["status"] == "complete", unknown
        assert "points per game" not in unknown["text"], unknown
        assert "2019-20" in unknown["text"], unknown

        repeated = settled(
            await turn(
                client,
                headers,
                message("Compare this season to last.", revision=following["revision"]),
            )
        )
        reply = repeated["exchanges"][-1]["reply"]
        assert reply["status"] == "complete", reply
        assert "31.0 points per game" in reply["text"], reply
        assert "30.0 points per game" in reply["text"], reply

        previous_only = settled(
            await turn(
                client,
                headers,
                message("What about last season?", revision=repeated["revision"]),
            )
        )["exchanges"][-1]["reply"]
        assert previous_only["status"] == "complete", previous_only
        assert "30.0 points per game" in previous_only["text"], previous_only
        assert "31.0 points per game" not in previous_only["text"], previous_only


async def test_each_season_keeps_its_explicit_venue_and_dates(runtime):
    await seed_comparison(runtime.url)
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=30
    ) as client:
        asymmetric = settled(
            await turn(
                client,
                token(),
                message("Compare Brunson's PPG away this season vs at home last season."),
            )
        )["exchanges"][-1]["reply"]
        calendar = settled(
            await turn(
                client,
                token(),
                message("Compare Brunson's PPG in October 2026 vs January 2026."),
            )
        )["exchanges"][-1]["reply"]
    assert asymmetric["status"] == "complete", asymmetric
    text = asymmetric["text"]
    assert "away (2026-27)" in text and "at home (2025-26)" in text, text
    assert "36.0 points per game" in text and "25.0 points per game" in text, text
    assert "26.0 points per game" not in text and "40.0 points per game" not in text, text
    assert calendar["status"] == "complete", calendar
    text = calendar["text"]
    assert "31.0 points per game" in text and "25.0 points per game" in text, text
    assert "2026-10-01" in text and "2026-01-01" in text, text
