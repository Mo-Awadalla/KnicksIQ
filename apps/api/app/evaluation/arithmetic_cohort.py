"""Recompute exploratory comparisons against the verified release, not their cited subset."""

from __future__ import annotations

from datetime import date
from typing import Any

from app.evaluation.arithmetic_core import (
    ARITHMETIC_MISMATCH,
    EXPANSION_MISMATCH,
    PLAYER,
    POPULATION_MISMATCH,
    SCOPE_MISMATCH,
    SUBJECT_MISMATCH,
    TEAM,
    ClaimView,
    Population,
    PopulationRow,
    Proof,
    blocked,
    counts_as,
    player_of,
    population_invalid,
    same,
    team_score,
)

_RECIPES = {
    "3pa_per_game": ("three_pointers_attempted", None, 1),
    "3pa_per_36": ("three_pointers_attempted", "minutes", 36),
    "3pa_rate": ("three_pointers_attempted", "field_goals_attempted", 100),
    "points_per_game": ("points", None, 1),
    "points_per_36": ("points", "minutes", 36),
    "minutes_per_game": ("minutes", None, 1),
    "fg_pct": ("field_goals_made", "field_goals_attempted", 100),
    "fg3_pct": ("three_pointers_made", "three_pointers_attempted", 100),
    "ft_pct": ("free_throws_made", "free_throws_attempted", 100),
    "ft_rate": ("free_throws_attempted", "field_goals_attempted", 100),
    "efg_pct": ("effective_makes", "field_goals_attempted", 100),
    "ts_pct": ("points", "true_shooting_attempts", 100),
    "rebounds_per_game": ("rebounds", None, 1),
    "turnovers_per_game": ("turnovers", None, 1),
    "steals_per_game": ("steals", None, 1),
    "blocks_per_game": ("blocks", None, 1),
    "rebounds_per_36": ("rebounds", "minutes", 36),
    "turnovers_per_36": ("turnovers", "minutes", 36),
    "steals_per_36": ("steals", "minutes", 36),
    "blocks_per_36": ("blocks", "minutes", 36),
    "assists_per_game": ("assists", None, 1),
    "assists_per_36": ("assists", "minutes", 36),
}
_SCOPE_KEYS = {"season_type", "opponent_id", "home_away", "game_result", "date_start", "date_end"}
_RECIPE = "cohort_comparison"


def _admits(game: dict[str, Any], scope: dict[str, str]) -> bool:
    day = game["game_date"]
    home = game["home_team_id"] == "NYK"
    result = scope.get("game_result")
    if result:
        score = team_score(game)
        if score is None or (score[0] > score[1]) != (result == "W"):
            return False
    return (
        (
            "opponent_id" not in scope
            or scope["opponent_id"] == game["away_team_id" if home else "home_team_id"]
        )
        and (
            game["season_type"] in {"regular", "playoffs"}
            if scope.get("season_type") == "combined"
            else "season_type" not in scope or scope["season_type"] == game["season_type"]
        )
        and ("home_away" not in scope or (scope["home_away"] == "home") == home)
        and scope.get("date_start", day) <= day <= scope.get("date_end", day)
    )


def _window(
    population: Population, rows: list[PopulationRow], spec: dict[str, Any]
) -> list[PopulationRow]:
    kind, value = spec.get("type"), spec.get("value")
    if kind in {"first_n", "last_n"}:
        if type(value) is not int or not 1 <= value <= min(len(rows), 40):
            return []
        return rows[:value] if kind == "first_n" else rows[-value:]
    if kind == "date_range":
        if (
            not isinstance(value, list)
            or len(value) != 2
            or not all(isinstance(d, str) for d in value)
        ):
            return []
        try:
            if any(date.fromisoformat(d).isoformat() != d for d in value):
                return []
        except ValueError:
            return []
        return [
            r for r in rows if value[0] <= population.games[r.game_id].row["game_date"] <= value[1]
        ]
    if set(spec) != {"type"}:
        return []
    if kind == "season":
        return rows
    if kind in {"pre_asb", "post_asb"}:
        days = sorted(
            {
                date.fromisoformat(game.row["game_date"])
                for game in population.games.values()
                if game.row["status"] == "final"
            }
        )
        gaps = [
            (right - left, left.isoformat(), right.isoformat())
            for left, right in zip(days, days[1:], strict=False)
            if left.month == right.month == 2 and 8 <= left.day <= 18 and 14 <= right.day <= 25
        ]
        if not gaps:
            return []
        _, before, after = max(gaps)
        return [
            r
            for r in rows
            if _admits(
                population.games[r.game_id].row,
                {"date_end": before} if kind == "pre_asb" else {"date_start": after},
            )
        ]
    if kind in {"away", "home"}:
        return [r for r in rows if _admits(population.games[r.game_id].row, {"home_away": kind})]
    if kind in {"wins", "losses"}:
        result = []
        for row in rows:
            score = team_score(population.games[row.game_id].row)
            if score and score[0] != score[1] and (score[0] > score[1]) == (kind == "wins"):
                result.append(row)
        return result
    return []


def prove(
    view: ClaimView,
    rows: list[dict[str, Any]],
    collections: list[str],
    population: Population,
) -> Proof:
    recipe = _RECIPES.get(view.metric.removeprefix("cohort:"))
    if recipe is None:
        return blocked("unsupported_cohort_metric")
    is_team = view.subject == "team:NYK"
    gap = population.gap(box=not is_team)
    if gap:
        return blocked(gap)
    player = player_of(view.subject)
    if (not is_team and player is None) or set(collections) != ({TEAM} if is_team else {PLAYER}):
        return population_invalid((SUBJECT_MISMATCH,), _RECIPE)
    spec = view.eligibility.get("cohort")
    bad_scope = population_invalid((SCOPE_MISMATCH,), _RECIPE)
    if not isinstance(spec, dict) or set(spec) != {
        "scope",
        "split",
        "baseline_window",
        "target_window",
        "opponents",
        "min_sample",
    }:
        return bad_scope
    first, second = spec["baseline_window"], spec["target_window"]
    floor, opponents, scope = spec["min_sample"], spec["opponents"], spec["scope"]
    if not all(
        isinstance(w, dict) and isinstance(w.get("type"), str) and set(w) <= {"type", "value"}
        for w in (first, second)
    ):
        return bad_scope
    pair = first["type"], second["type"]
    split = {
        ("first_n", "last_n"): "first_last",
        ("pre_asb", "post_asb"): "all_star",
        ("away", "home"): "home_away",
        ("losses", "wins"): "wins_losses",
        ("season", "opponents"): "opponents",
    }.get(pair, "custom")
    if split != spec["split"] or (
        split == "custom"
        and (
            pair[0] not in {"season", "pre_asb", "date_range"}
            or pair[1] not in {"pre_asb", "post_asb", "last_n", "date_range"}
        )
    ):
        return bad_scope
    if not isinstance(floor, dict) or set(floor) != {"games", "minutes"}:
        return bad_scope
    minimum, minutes = floor["games"], floor["minutes"]
    if (
        not isinstance(opponents, list)
        or (split == "opponents" and not opponents)
        or any(not isinstance(t, str) for t in opponents)
        or len(set(opponents)) != len(opponents)
        or "NYK" in opponents
        or type(minutes) is not int
        or not 0 <= minutes <= 2400
        or (is_team and (minutes or "minutes" in recipe[:2]))
        or not isinstance(scope, dict)
        or not scope.keys() <= _SCOPE_KEYS
        or not all(isinstance(value, str) and value for value in scope.values())
        or scope.get("home_away") not in {None, "home", "away"}
        or scope.get("game_result") not in {None, "W", "L"}
        or scope.get("season_type") not in {None, "regular", "play_in", "playoffs", "combined"}
        or type(minimum) is not int
        or not 4 <= minimum <= 40
    ):
        return population_invalid((SCOPE_MISMATCH,), _RECIPE)
    game_ids = {
        gid
        for gid, g in population.games.items()
        if g.row["status"] == "final"
        and "NYK" in (g.row["home_team_id"], g.row["away_team_id"])
        and _admits(g.row, scope)
        and (
            split == "opponents"
            or not opponents
            or g.row["home_team_id"] in opponents
            or g.row["away_team_id"] in opponents
        )
    }
    if is_team:
        team_rows = {r.game_id: r for r in population.team if r.row["team_id"] == "NYK"}
        if not game_ids <= team_rows.keys():
            return population_invalid((POPULATION_MISMATCH,), _RECIPE)
        eligible = [team_rows[gid] for gid in population.ordered(game_ids) or ()]
    else:
        eligible = [
            row
            for row in population.appearances(player, game_ids) or ()
            if row.row["team_id"] == "NYK"
        ]
    baseline = _window(population, eligible, first)
    if split == "opponents":
        current = [
            row
            for row in eligible
            if any(
                population.games[row.game_id].row[key] in opponents
                for key in ("home_team_id", "away_team_id")
            )
        ]
    else:
        current = _window(population, eligible, second)
    inclusive = first["type"] == "season"
    if not baseline or not current or (inclusive and len(baseline) == len(current)):
        return population_invalid((POPULATION_MISMATCH,), _RECIPE)
    members = baseline if inclusive else baseline + current
    if len({r.game_id for r in members}) != len(members):
        return population_invalid((POPULATION_MISMATCH,), _RECIPE)
    expected_rows = {row.row["nba_game_id"]: row.row for row in members}
    cited = {row.get("nba_game_id"): row for row in rows}
    if len(cited) != len(rows) or cited != expected_rows:
        return population_invalid((EXPANSION_MISMATCH,), _RECIPE)
    if (
        set(view.game_ids) != {row.game_id for row in members}
        or len(view.game_ids) != len(members)
        or not counts_as(view.sample_size, len(members))
        or view.denominator is not None
    ):
        return population_invalid((POPULATION_MISMATCH,), _RECIPE)
    numerator_column, denominator_column, scale = recipe
    expected: dict[str, Any] = {}
    sample_floor = {
        "minutes": 90,
        "field_goals_attempted": 25,
        "three_pointers_attempted": 25,
        "free_throws_attempted": 25,
        "true_shooting_attempts": 50,
    }.get(denominator_column, 0)
    low_sample = False
    estimates = []
    expected["denominator_name"] = denominator_column or ("games" if is_team else "appearances")
    for target, group in ((False, baseline), (True, current)):
        if numerator_column == "effective_makes":
            numerator = sum(
                row.row["field_goals_made"] + row.row["three_pointers_made"] / 2 for row in group
            )
        else:
            numerator = sum(row.row[numerator_column] for row in group)
        if denominator_column == "true_shooting_attempts":
            denominator = sum(
                2 * row.row["field_goals_attempted"] + 0.88 * row.row["free_throws_attempted"]
                for row in group
            )
        elif denominator_column is None:
            denominator = len(group)
        else:
            denominator = sum(row.row[denominator_column] for row in group)
        if denominator <= 0:
            return population_invalid((ARITHMETIC_MISMATCH,), _RECIPE)
        estimate = scale * numerator / denominator
        estimates.append(estimate)
        expected["target_value" if target else "baseline_value"] = round(estimate, 4)
        expected["sample_size_games" if target else "baseline_sample_size"] = len(group)
        expected["numerator" if target else "baseline_numerator"] = numerator
        expected["denominator_value" if target else "baseline_denominator"] = denominator
        expected["date_coverage" if target else "baseline_date_coverage"] = [
            population.games[group[index].game_id].row["game_date"] for index in (0, -1)
        ]
        low_sample |= len(group) < minimum or denominator < sample_floor
        if minutes:
            low_sample |= sum(r.row["minutes"] for r in group) < minutes
    expected["delta"] = round(estimates[1] - estimates[0], 4)
    expected["low_sample_warning"] = low_sample
    actual = view.value
    if not isinstance(actual, dict) or actual.keys() != expected.keys():
        return population_invalid((ARITHMETIC_MISMATCH,), _RECIPE)
    for key, value in expected.items():
        valid = (
            same(actual[key], value, 1e-6)
            if type(value) in {float, int}
            else type(actual[key]) is type(value) and actual[key] == value
        )
        if not valid:
            return population_invalid((ARITHMETIC_MISMATCH,), _RECIPE)
    return Proof("verified", _RECIPE, population_cited=True)
