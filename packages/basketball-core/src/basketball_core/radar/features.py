"""Box-score style features for radar embeddings, standard library only.

A player's feature rows are the player's game rows plus both team box rows of
every game the player appeared in; the team rows supply pace and the team and
opponent totals behind usage and percentage features. A team side's rows are
its own boxes for offense and opponents' boxes for defense. Each team row
includes the defensive rebounds of the other team in that game.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from basketball_core.analytics.calculations import true_shooting_attempts

PSEUDO_ATTEMPTS = 50.0
PRIORS = {"fg2_pct": 0.53, "fg3_pct": 0.36, "ft_pct": 0.78}

PER_36 = {
    "points_per_36": ("points",),
    "3pa_per_36": ("fg3a",),
    "assists_per_36": ("ast",),
    "rebounds_per_36": ("oreb", "dreb"),
    "turnovers_per_36": ("tov",),
    "steals_per_36": ("stl",),
    "blocks_per_36": ("blk",),
}
SHOOTING = [
    "3pa_rate",
    "fg_pct",
    "ft_rate",
    "fg2_pct",
    "fg3_pct",
    "ft_pct",
    "efg_pct",
    "ts_pct",
    "tov_pct",
]
PLAYER_FEATURES = [
    "minutes_per_game",
    *PER_36,
    *SHOOTING,
    "usage_rate",
    "fga_per_100",
    "fta_per_100",
    "oreb_per_100",
    "dreb_per_100",
    "pf_per_100",
    "oreb_pct",
    "dreb_pct",
    "ast_pct",
    "stl_pct",
    "blk_pct",
]
TEAM_PER_100 = ["points", "fga", "fta", "fg3a", "ast", "tov", "oreb", "dreb", "stl", "blk", "pf"]
TEAM_FEATURES = [
    "pace",
    *PER_36,
    *SHOOTING,
    *(f"{s}_per_100" for s in TEAM_PER_100),
    "ast_rate",
    "oreb_pct",
]
STATS = (
    "minutes",
    "points",
    "fga",
    "fgm",
    "fg3a",
    "fg3m",
    "fta",
    "ftm",
    "oreb",
    "dreb",
    "ast",
    "tov",
    "stl",
    "blk",
    "pf",
)


def _ratio(numerator: float, denominator: float, scale: float = 100.0) -> float:
    return scale * numerator / denominator if denominator > 0 else 0.0


def _shrunk(made: float, attempts: float, key: str) -> float:
    return 100.0 * (made + PSEUDO_ATTEMPTS * PRIORS[key]) / (attempts + PSEUDO_ATTEMPTS)


def possessions(row: Mapping[str, Any]) -> float:
    return row["fga"] - row["oreb"] + row["tov"] + 0.44 * row["fta"]


def _totals(rows: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    return {key: float(sum(row[key] for row in rows)) for key in STATS}


def _common(t: Mapping[str, float]) -> dict[str, float]:
    fga, fg3a, fta = t["fga"], t["fg3a"], t["fta"]
    values = {
        key: _ratio(sum(t[s] for s in stats), t["minutes"], 36.0) for key, stats in PER_36.items()
    }
    values.update(
        {
            "3pa_rate": _ratio(fg3a, fga),
            "fg_pct": _ratio(t["fgm"], fga),
            "ft_rate": _ratio(fta, fga),
            "fg2_pct": _shrunk(t["fgm"] - t["fg3m"], fga - fg3a, "fg2_pct"),
            "fg3_pct": _shrunk(t["fg3m"], fg3a, "fg3_pct"),
            "ft_pct": _shrunk(t["ftm"], fta, "ft_pct"),
            "efg_pct": _ratio(t["fgm"] + 0.5 * t["fg3m"], fga),
            "ts_pct": _ratio(t["points"], true_shooting_attempts(fga, fta)),
            "tov_pct": _ratio(t["tov"], fga + 0.44 * fta + t["tov"]),
        }
    )
    return values


def _team_values(rows: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    t = _totals(rows)
    # Team boxes sum the minutes of five players on court, including overtime.
    t["minutes"] /= 5.0
    poss = sum(possessions(row) for row in rows)
    values = _common(t)
    values["pace"] = _ratio(poss, t["minutes"], 48.0)
    values.update({f"{s}_per_100": _ratio(t[s], poss) for s in TEAM_PER_100})
    values["ast_rate"] = _ratio(t["ast"], t["fgm"])
    opportunities = t["oreb"] + sum(row["opponent_dreb"] for row in rows)
    values["oreb_pct"] = _ratio(t["oreb"], opportunities)
    return {key: values[key] for key in TEAM_FEATURES}


def _player_values(
    players: Sequence[Mapping[str, Any]], teams: Sequence[Mapping[str, Any]]
) -> dict[str, float]:
    boxes = {(row["game_id"], row["entity_id"]): row for row in teams}
    on = dict.fromkeys(("poss", "plays", "fgm", "oreb", "dreb", "opp_fg2a"), 0.0)
    for row in players:
        own = boxes.get((row["game_id"], row["team_id"]))
        opp = boxes.get((row["game_id"], row["opponent_team_id"]))
        if own is None or opp is None:
            raise ValueError(
                f"player {row['entity_id']} game {row['game_id']} lacks both team box rows"
            )
        share = 5.0 * row["minutes"] / own["minutes"]
        on["poss"] += share * 0.5 * (possessions(own) + possessions(opp))
        on["plays"] += share * (own["fga"] + 0.44 * own["fta"] + own["tov"])
        on["fgm"] += share * own["fgm"]
        on["oreb"] += share * (own["oreb"] + opp["dreb"])
        on["dreb"] += share * (own["dreb"] + opp["oreb"])
        on["opp_fg2a"] += share * (opp["fga"] - opp["fg3a"])
    t = _totals(players)
    values = _common(t)
    values.update(
        {
            "minutes_per_game": t["minutes"] / len(players),
            "usage_rate": _ratio(t["fga"] + 0.44 * t["fta"] + t["tov"], on["plays"]),
            **{
                f"{s}_per_100": _ratio(t[s], on["poss"])
                for s in ("fga", "fta", "oreb", "dreb", "pf")
            },
            "oreb_pct": _ratio(t["oreb"], on["oreb"]),
            "dreb_pct": _ratio(t["dreb"], on["dreb"]),
            "ast_pct": _ratio(t["ast"], on["fgm"] - t["fgm"]),
            "stl_pct": _ratio(t["stl"], on["poss"]),
            "blk_pct": _ratio(t["blk"], on["opp_fg2a"]),
        }
    )
    return {key: values[key] for key in PLAYER_FEATURES}


def feature_values(rows: list[dict]) -> dict[str, float]:
    """Return one subject's features; player rows switch to player features."""
    players = [row for row in rows if row["entity_type"] == "player"]
    teams = [row for row in rows if row["entity_type"] == "team"]
    if len({row["entity_id"] for row in players}) > 1:
        raise ValueError("feature rows mix several players")
    subject = players or teams
    if not subject:
        raise ValueError("feature rows are empty")
    return _player_values(players, teams) if players else _team_values(teams)


def standardize(values: dict[str, float], model: dict) -> dict[str, float]:
    return {
        name: (values[name] - mean) / scale
        for name, mean, scale in zip(
            model["features"], model["means"], model["scales"], strict=True
        )
    }


def project_scores(scores: dict[str, float], model: dict) -> list[float]:
    z = [scores[name] for name in model["features"]]
    return [
        math.fsum(weight * value for weight, value in zip(row, z, strict=True))
        for row in model["components"]
    ]


def project(values: dict[str, float], model: dict) -> list[float]:
    """Project raw features with the same season's normalization and axes."""
    return project_scores(standardize(values, model), model)
