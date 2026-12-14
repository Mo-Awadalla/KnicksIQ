"""Phase policy on the public streaming route, with two distinct fixture populations."""

import re

import httpx
from app.models.box_score import PlayerGameStat
from app.models.game import Game
from app.tests.support.chat_client import plan, runtime, text_call, token
from app.tests.test_chat_fan_journeys import exchange, seed
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

__all__ = ["runtime"]


async def conversation(runtime, *questions):
    await seed(runtime)
    await plan(
        runtime, [text_call(" ".join(f"[[f{i}]]" for i in range(1, n + 1))) for _, n in questions]
    )
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        headers, rev = token(), 0
        answers = []
        for question, _ in questions:
            answer, rev = await exchange(client, headers, question, rev)
            answers.append(answer.lower())
    return answers


async def test_team_record_switches_between_three_populations(runtime):
    regular, playoffs, combined, reset = await conversation(
        runtime,
        ("What was the Knicks record this season?", 1),
        ("What about the playoffs?", 1),
        ("Combine both.", 1),
        ("Only the regular season again.", 1),
    )
    for text, wins, losses, phase in [
        (regular, 8, 5, "regular season"),
        (playoffs, 0, 2, "playoff"),
        (combined, 8, 7, "playoff"),
        (reset, 8, 5, "regular season"),
    ]:
        assert phase in text and f"{wins} wins" in text and f"{losses} losses" in text, text
        assert f"{wins + losses} games" in text, text
        assert text.count("2025-26") == 1, text
    assert "regular season" in combined and "playoff" not in regular


async def test_player_total_average_and_referential_followups(runtime):
    points, post, assists, both, average, default = await conversation(
        runtime,
        ("How many total points did Jalen Brunson score?", 1),
        ("And in the postseason?", 1),
        ("How many assists did he have?", 1),
        ("How many points did he score including the playoffs?", 1),
        ("What was his scoring average in the regular season and playoffs combined?", 1),
        ("What was his scoring average this season?", 1),
    )
    for text, value, phase in [
        (points, "275 points", "regular season"),
        (post, "40 points", "playoff"),
        (assists, "14 assists", "playoff"),
        (both, "315 points", "playoff"),
        (average, "22.5 points per game", "playoff"),
        (default, "22.9 points per game", "regular season"),
    ]:
        assert "brunson" in text and value in text and phase in text, text
    assert "14 appearances" in average and "12 appearances" in default


async def test_regular_versus_playoffs_is_not_a_blended_average(runtime):
    player, assists, short, team = await conversation(
        runtime,
        ("Compare Brunson's PPG in the regular season vs the playoffs.", 2),
        ("And total assists?", 2),
        ("How many assists in the playoffs?", 1),
        ("Compare the Knicks record in the regular season and the playoffs.", 1),
    )
    assert re.search(r"regular season.*22\.9.*playoff.*20(?:\.0)?", player), player
    assert "22.5" not in player
    assert "brunson" in short and "14 assists" in short and "playoff" in short, short
    assert re.search(r"regular season.*70 total assists.*playoff.*14 total assists", assists), (
        assists
    )
    assert re.search(r"8 wins.*5 losses.*regular season.*0 wins.*2 losses.*playoff", team), team
    assert "13 games" in team and "2 games" in team and "15 games" not in team


async def test_nba_finals_filter_does_not_expand_to_the_full_playoffs(runtime):
    await seed(runtime)
    engine = create_async_engine(runtime.url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            for day, series in [(26, "0042500301"), (27, "0042500401")]:
                await db.execute(
                    update(Game)
                    .where(Game.nba_game_id == f"fan-{day}")
                    .values(nba_game_id=series, source_name="NbaApiDataSource")
                )
    finally:
        await engine.dispose()
    await plan(runtime, [text_call("[[f1]]") for _ in range(3)])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        headers = token()
        playoffs, rev = await exchange(client, headers, "What was the Knicks playoff record?", 0)
        finals, rev = await exchange(client, headers, "And the NBA Finals?", rev)
        east, _ = await exchange(
            client,
            headers,
            "How many points did Brunson score in the Eastern Conference Finals?",
            rev,
        )
    assert "2 losses" in playoffs
    assert "NBA Finals" in finals and "1 loss" in finals and "2 losses" not in finals, finals
    assert "18 points" in east and "2026-02-26" in east, east


async def test_postseason_date_overrides_the_default_and_stays_pinned(runtime):
    default, game, score, season = await conversation(
        runtime,
        ("How many points did Brunson score this season?", 1),
        ("How many points did he score on February 26, 2026?", 1),
        ("What was the final score of that game?", 1),
        ("How many points did Brunson score this season?", 1),
    )
    assert "275 points" in default and "275 points" in season
    assert "18 points" in game and "2026-02-26" in game
    assert "2026-02-26" in score and "120" in score and "110" in score


async def test_player_windows_skip_dnp_but_explicit_team_games_do_not(runtime):
    await seed(runtime)
    engine = create_async_engine(runtime.url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            game = select(Game.id).where(Game.nba_game_id == "fan-24")
            await db.execute(
                update(PlayerGameStat)
                .where(PlayerGameStat.game_id == game.scalar_subquery())
                .values(minutes=0, points=0, three_pointers_made=0, three_pointers_attempted=0)
            )
    finally:
        await engine.dispose()
    await plan(runtime, [text_call("[[f1]]") for _ in range(3)])
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        headers = token()
        player, rev = await exchange(
            client, headers, "How many points did Brunson score in his last five games?", 0
        )
        team, rev = await exchange(
            client,
            headers,
            "How many points did Brunson score over the Knicks' last five games?",
            rev,
        )
        back, _ = await exchange(
            client, headers, "How many threes did he make in his last five games?", rev
        )
    assert "105 points" in player and "5 appearances" in player, player
    assert "80 points" in team and "4 appearances" in team, team
    assert "11 made threes" in back and "5 appearances" in back, back


async def test_aggregate_windows_filter_before_counting_and_keep_explicit_totals(runtime):
    last, after, season, combined = await conversation(
        runtime,
        ("How many total points did Brunson score in his last five appearances?", 1),
        ("How many points did Brunson score after the All-Star break?", 1),
        ("How many total points did the Knicks score?", 1),
        ("How many total points did the Knicks score including playoffs?", 1),
    )
    assert "100 points" in last and "5 appearances" in last, last
    assert "100 points" in after and "regular season" in after, after
    assert "1436" in season and "regular season" in season, season
    assert "1656" in combined and "playoff" in combined, combined
