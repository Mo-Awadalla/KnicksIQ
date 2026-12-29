"""Answers over fixture box scores, including persistence and stream replay."""

import re

import httpx
from app.tests.support.chat_client import runtime, token
from app.tests.support.two_seasons import two_seasons
from app.tests.test_chat_fan_journeys import exchange
from app.tests.test_chat_season_compare_http import seed_comparison

__all__ = ["runtime"]


def connect(runtime):
    return httpx.AsyncClient(base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"})


async def test_matched_player_changes_not_current_values(runtime):
    await two_seasons(runtime.url)
    async with connect(runtime) as client:
        headers = token()
        plain, rev = await exchange(
            client,
            headers,
            "Compare Hart and Bridges' three-point percentages this season vs last season.",
            0,
        )
        assert "20.0%" in plain and "25.0%" in plain and "40.0%" in plain, plain
        assert "percentage points" not in plain, plain
        drop, _ = await exchange(client, headers, "Which of them fell further?", rev)
        assert drop.index("Hart") < drop.index("Bridges") and "20.0 percentage points" in drop, drop
        assert "15.0" in drop and "2025-26" in drop and "2026-27" in drop, drop
        for subject, direction, other, expected in (
            ("Hart", "more", "Bridges", "Yes"),
            ("Bridges", "more", "Hart", "No"),
            ("Hart", "less", "Bridges", "No"),
        ):
            answer, _ = await exchange(
                client,
                token(),
                f"Did {subject}'s three point percentage fall {direction} than {other}'s "
                "from 2025-26 to 2026-27?",
                0,
            )
            assert answer.startswith(expected) and "20.0" in answer and "15.0" in answer, answer
        up, _ = await exchange(
            client,
            token(),
            "Who increased his points per game more from last season to this season, "
            "Brunson or Shamet?",
            0,
        )
        assert up.index("Shamet") < up.index("Brunson") and "3.0" in up, up
        implicit, _ = await exchange(
            client, token(), "Did Hart's three point percentage fall more than Bridges'?", 0
        )
        assert implicit.startswith("Yes") and "2025-26" in implicit and "2026-27" in implicit, (
            implicit
        )


async def test_percentage_points_are_a_unit_not_a_second_stat(runtime):
    await two_seasons(runtime.url)
    async with connect(runtime) as client:
        for question in (
            "By how many percentage points did Bridges' three point percentage fall "
            "from last season to this season?",
            "How many percentage points lower is it this season?",
        ):
            headers = token()
            rev = 0
            if "is it" in question:
                _, rev = await exchange(
                    client, headers, "What was Bridges' three point percentage last season?", 0
                )
            answer, _ = await exchange(client, headers, question, rev)
            assert "15.0 percentage points" in answer and "points per game" not in answer, answer
            assert "20 of 80" in answer and "40 of 100" in answer, answer
        gap, _ = await exchange(
            client,
            token(),
            "What's the gap in three point percentage between Shamet and Hart this season, "
            "in percentage points?",
            0,
        )
        assert "20.0 percentage points" in gap and "total points" not in gap, gap
        shoots, _ = await exchange(
            client, token(), "Has Shamet made more three pointers than Brunson this season?", 0
        )
        assert shoots.startswith("No") and "60" in shoots and "40" in shoots, shoots
        missing, _ = await exchange(
            client,
            token(),
            "Who had a higher free throw percentage, Bridges or Hart this season?",
            0,
        )
        assert "no attempts" in missing.lower() and "0.0%" not in missing, missing


async def test_named_subset_rank_ordinal_and_ties(runtime):
    await two_seasons(runtime.url)
    async with connect(runtime) as client:
        for order, expected in (
            ("highest to lowest", ["Shamet", "Bridges", "Hart"]),
            ("lowest to highest", ["Hart", "Bridges", "Shamet"]),
        ):
            ranked, _ = await exchange(
                client,
                token(),
                f"Rank Hart, Shamet and Bridges by points per game this season, {order}.",
                0,
            )
            assert "Brunson" not in ranked, ranked
            assert sorted(expected, key=ranked.index) == expected, ranked
            assert "12.0" in ranked and "10.0" in ranked and "8.0" in ranked, ranked
        second, _ = await exchange(
            client,
            token(),
            "Among Brunson, Hart and Bridges, who is second in points per game this season?",
            0,
        )
        assert re.search(r"Bridges.{0,20}second|second.{0,20}Bridges", second, re.I), second
        assert "10.0" in second and "Shamet" not in second, second
        headers = token()
        _, rev = await exchange(
            client, headers, "Give me points per game for Shamet, Hart and Bridges this season.", 0
        )
        following, _ = await exchange(client, headers, "Who is second among those three?", rev)
        assert re.search(r"Bridges.{0,20}second|second.{0,20}Bridges", following, re.I), following
        tied, _ = await exchange(
            client, token(), "Who had fewer total assists this season, Hart or Bridges?", 0
        )
        assert "tie" in tied.lower() and "40" in tied, tied


async def test_total_sum_gap_and_individual_values_are_distinct(runtime):
    await two_seasons(runtime.url)
    async with connect(runtime) as client:
        for qualifier in ("individually", "combined"):
            answer, _ = await exchange(
                client,
                token(),
                f"How many total points have Bridges and Hart scored {qualifier} this season?",
                0,
            )
            assert "200" in answer and "160" in answer, answer
            assert ("360" in answer) == (qualifier == "combined"), answer
        diff, _ = await exchange(
            client,
            token(),
            "How many more total rebounds does Hart have than Bridges this season?",
            0,
        )
        assert "60 rebounds" in diff and "140" in diff and "80" in diff, diff
        headers = token()
        _, rev = await exchange(
            client, headers, "Give me Brunson and Hart's points per game this season.", 0
        )
        gap, _ = await exchange(client, headers, "What's the gap between them?", rev)
        assert "18.0 points per game" in gap and "26.0" in gap and "8.0" in gap, gap
        for word, leader in (("more", "Hart"), ("fewer", "Bridges")):
            winner, _ = await exchange(
                client, token(), f"Who has {word} total rebounds this season, Hart or Bridges?", 0
            )
            assert leader in winner.split(".")[0] and "60 rebounds" in winner, winner


async def test_directional_splits_and_rates_keep_their_denominators(runtime):
    await seed_comparison(runtime.url)
    async with connect(runtime) as client:
        for first, word, second, expected in (
            ("at home", "fewer", "on the road", "No"),
            ("on the road", "fewer", "at home", "Yes"),
            ("at home", "more", "on the road", "Yes"),
        ):
            split, _ = await exchange(
                client,
                token(),
                f"Does Brunson average {word} assists per game {first} than {second} this season?",
                0,
            )
            assert split.startswith(expected) and "2.0 assists per game" in split, split
            assert "6.0" in split and "4.0" in split and "1 appearance" in split, split
        headers = token()
        _, rev = await exchange(
            client, headers, "Compare Brunson's PPG at home and away this season.", 0
        )
        answer, _ = await exchange(client, headers, "Which is higher and by how much?", rev)
        assert "away" in answer.split(".")[0].lower() and "10.0 points per game" in answer, answer
        loss, _ = await exchange(
            client,
            token(),
            "How much higher are Brunson's points per game in wins than in losses this season?",
            0,
        )
        assert "losses" in loss.split(".")[0].lower() and "10.0 points per game" in loss, loss
        delta, _ = await exchange(
            client,
            token(),
            "How many more assists per game is Brunson averaging than last season?",
            0,
        )
        assert "2.3" in delta and "higher" in delta and "3 appearances" in delta, delta
        missing, _ = await exchange(
            client,
            token(),
            "How much higher is Brady Example's PPG this season than last season?",
            0,
        )
        assert "No appearances" in missing and "0.0 points" not in missing, missing


async def test_team_change_keeps_the_numeric_question_and_corrects_direction(runtime):
    await seed_comparison(runtime.url)
    async with connect(runtime) as client:
        result, _ = await exchange(
            client,
            token(),
            "How much has the Knicks' scoring in points per game fallen compared with last season?",
            0,
        )
        assert "4.0" in result and "lower" in result and "109.0" in result and "105.0" in result, (
            result
        )
        reversed_order, _ = await exchange(
            client, token(), "Was the Knicks' PPG higher last season than this season?", 0
        )
        assert reversed_order.startswith("Yes") and "4.0" in reversed_order, reversed_order
        rise, _ = await exchange(
            client, token(), "Did Brunson's PPG decrease from last season to this season?", 0
        )
        assert rise.startswith("No") and "1.0 per game higher" in rise, rise


async def test_a_season_followup_carries_the_population_not_specific_game_ids(runtime):
    await seed_comparison(runtime.url)
    async with connect(runtime) as client:
        headers = token()
        earlier, rev = await exchange(
            client, headers, "What was Brunson's three-point percentage away last season?", 0
        )
        assert "away" in earlier and "2 of 4" in earlier, earlier
        result, _ = await exchange(
            client, headers, "How many percentage points lower is it this season?", rev
        )
        assert "16.7 percentage points lower" in result, result
        assert "2 of 4" in result and "1 of 3" in result and "6 of 10" not in result, result

        gap, _ = await exchange(
            client,
            token(),
            "How many more total points did Brunson score than Towns at home this season?",
            0,
        )
        assert "2 points" in gap and "26" in gap and "24" in gap and "at home" in gap, gap
        choice, _ = await exchange(
            client,
            token(),
            "Is Brunson averaging more points per game at home or away this season?",
            0,
        )
        assert choice.lower().startswith("away") and "10.0 points per game" in choice, choice
        assert choice.count("Jalen Brunson") == choice.count("2026-27") == 1, choice
        assert choice.count("1 appearance") == 2 and "26.0" in choice and "36.0" in choice


async def test_the_gap_between_declines_and_the_lowest_named_shooter(runtime):
    await two_seasons(runtime.url)
    async with connect(runtime) as client:
        difference, _ = await exchange(
            client,
            token(),
            "By how many more percentage points did Hart's three-point percentage "
            "fall than Bridges' from last season to this season?",
            0,
        )
        assert re.search(r"\b5\.0 percentage points", difference) and "Hart" in difference, (
            difference
        )
        assert "20.0" in difference and "15.0" in difference, difference
        least, _ = await exchange(
            client,
            token(),
            "Among Shamet, Brunson and Bridges, who had the lowest "
            "three-point percentage this season?",
            0,
        )
        assert "Bridges" in least.split(".")[0] and "25.0%" in least and "Hart" not in least, least
