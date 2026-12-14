"""Offline PCA fit of season radar models and window profiles (NumPy, offline only)."""

from __future__ import annotations

import math
from collections import defaultdict

import numpy as np
from basketball_core.radar.features import (
    PLAYER_FEATURES,
    TEAM_FEATURES,
    feature_values,
    project_scores,
    standardize,
)

SIDES = ("player", "offense", "defense")
SWEEP = (4, 6, 8, 10, 12, 16, 24)
WINDOWS = ("season", "pre_asb", "post_asb", "rolling_15g", "playoffs")
ROLLING_GAMES = 15
CONSTANT_TOLERANCE = 1e-9


def _thresholds(team_games: int) -> dict:
    """Minimums scale with team games played so an in-progress season still fits."""
    return {
        "team_games": team_games,
        "fit": {
            "player": {"minutes": 6.0 * team_games, "games": math.ceil(0.25 * team_games)},
            "team": {"minutes": 0.0, "games": math.ceil(0.25 * team_games)},
        },
        "emit": {
            "player": {
                "season": {"minutes": 3.0 * team_games, "games": math.ceil(0.12 * team_games)},
                "pre_asb": {"minutes": 150.0, "games": 8},
                "post_asb": {"minutes": 150.0, "games": 8},
                "rolling_15g": {"minutes": 150.0, "games": ROLLING_GAMES},
                "playoffs": {"minutes": 60.0, "games": 3},
            },
            "team": {
                "season": {"minutes": 0.0, "games": math.ceil(0.12 * team_games)},
                "pre_asb": {"minutes": 0.0, "games": 8},
                "post_asb": {"minutes": 0.0, "games": 8},
                "rolling_15g": {"minutes": 0.0, "games": ROLLING_GAMES},
                "playoffs": {"minutes": 0.0, "games": 4},
            },
        },
    }


def _order(row: dict) -> tuple[str, str]:
    return row["game_date"], row["game_id"]


def _validate(rows: list[dict], season: str) -> None:
    seen = set()
    for row in rows:
        if row["season"] != season:
            raise ValueError(f"row season {row['season']} differs from {season}")
        if row["entity_type"] not in {"player", "team"} or row["phase"] not in {
            "regular",
            "playoffs",
        }:
            raise ValueError(f"bad row kind {row['entity_type']}/{row['phase']}")
        key = (row["entity_type"], row["entity_id"], row["game_id"])
        if key in seen:
            raise ValueError(f"duplicate row {key}")
        seen.add(key)


def _subjects(
    rows: list[dict], boxes: dict[str, dict[str, dict]]
) -> dict[str, dict[str, list[dict]]]:
    grouped: dict[str, dict[str, list[dict]]] = {side: defaultdict(list) for side in SIDES}
    for row in rows:
        if row["entity_type"] == "player":
            grouped["player"][row["entity_id"]].append(row)
        else:
            other = boxes[row["game_id"]].get(row["opponent_team_id"])
            if other is None or other["opponent_team_id"] != row["team_id"]:
                raise ValueError(f"Missing opposing box score for {row['game_id']}")
            paired = {**row, "opponent_dreb": other["dreb"]}
            grouped["offense"][row["entity_id"]].append(paired)
            grouped["defense"][row["opponent_team_id"]].append(paired)
    return {
        side: {key: sorted(found, key=_order) for key, found in sorted(by.items())}
        for side, by in grouped.items()
    }


def _windows(rows: list[dict], break_dates: tuple[str, str]) -> dict[str, list[dict]]:
    regular = [row for row in rows if row["phase"] == "regular"]
    return {
        "season": regular,
        "pre_asb": [row for row in regular if row["game_date"] <= break_dates[0]],
        "post_asb": [row for row in regular if row["game_date"] >= break_dates[1]],
        "rolling_15g": regular[-ROLLING_GAMES:] if len(regular) >= ROLLING_GAMES else [],
        "playoffs": [row for row in rows if row["phase"] == "playoffs"],
    }


def _meets(rows: list[dict], minimum: dict) -> bool:
    return (
        len(rows) >= minimum["games"] and sum(row["minutes"] for row in rows) >= minimum["minutes"]
    )


def _ranks(queries: np.ndarray, targets: np.ndarray) -> np.ndarray:
    """Rank of each query's own target by cosine; ties count against it."""

    def unit(matrix: np.ndarray) -> np.ndarray:
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        return np.divide(matrix, norms, out=np.zeros_like(matrix), where=norms > 0)

    sims = unit(queries) @ unit(targets).T
    own = np.diag(sims)[:, None]
    return (sims >= own).sum(axis=1)


def _fit_side(matrix: np.ndarray, features: list[str]) -> dict:
    means = matrix.mean(axis=0)
    spread = matrix.std(axis=0)
    constant = spread <= CONSTANT_TOLERANCE * np.maximum(1.0, np.abs(means))
    scales = np.where(constant, 1.0, spread)
    z = (matrix - means) / scales
    z[:, constant] = 0.0
    _, singular, axes = np.linalg.svd(z, full_matrices=False)
    axes[:, constant] = 0.0
    for row in axes:
        lead = int(np.argmax(np.abs(row)))
        if row[lead] < 0:
            row *= -1.0
    energy = singular**2
    ratio = energy / energy.sum() if energy.sum() > 0 else energy
    return {
        "means": means,
        "scales": scales,
        "axes": axes,
        "ratio": ratio,
        "constant": [name for name, flag in zip(features, constant, strict=True) if flag],
    }


def _sweep(fit: dict, odd: np.ndarray, even: np.ndarray, candidates: list[int]) -> list[dict]:
    a = ((odd - fit["means"]) / fit["scales"]) @ fit["axes"].T
    b = ((even - fit["means"]) / fit["scales"]) @ fit["axes"].T
    cumulative = np.cumsum(fit["ratio"])
    rows = []
    for d in candidates:
        ranks = np.concatenate([_ranks(a[:, :d], b[:, :d]), _ranks(b[:, :d], a[:, :d])])
        rows.append(
            {
                "d": d,
                "cumulative_variance": float(cumulative[d - 1]) if d <= len(cumulative) else 1.0,
                "top1": float((ranks <= 1).mean()),
                "top3": float((ranks <= 3).mean()),
                "subjects": int(len(odd)),
            }
        )
    return rows


def _components_for(cumulative: np.ndarray, share: float) -> int:
    return int(np.searchsorted(cumulative, share - 1e-12) + 1)


def fit_season(
    rows: list[dict], season: str, break_dates: tuple[str, str]
) -> tuple[list[dict], list[dict]]:
    _validate(rows, season)
    boxes: dict[str, dict[str, dict]] = defaultdict(dict)
    for row in rows:
        if row["entity_type"] == "team":
            boxes[row["game_id"]][row["team_id"]] = row

    def inputs(side: str, subject_rows: list[dict]) -> list[dict]:
        if side != "player":
            return subject_rows
        return subject_rows + [
            box for row in subject_rows for box in boxes[row["game_id"]].values()
        ]

    subjects = _subjects(rows, boxes)
    team_games = max(
        (len(_windows(found, break_dates)["season"]) for found in subjects["offense"].values()),
        default=0,
    )
    if not team_games:
        raise ValueError(f"{season} has no regular-season team rows")
    limits = _thresholds(team_games)
    names = {"player": PLAYER_FEATURES, "offense": TEAM_FEATURES, "defense": TEAM_FEATURES}

    fits, halves = {}, {}
    for side in SIDES:
        kind = "player" if side == "player" else "team"
        sample = [
            found
            for found in subjects[side].values()
            if _meets(_windows(found, break_dates)["season"], limits["fit"][kind])
        ]
        sample = [_windows(found, break_dates)["season"] for found in sample]
        if len(sample) < 3:
            raise ValueError(f"{season} {side} has {len(sample)} eligible subjects")

        def matrix(groups: list[list[dict]], side: str = side) -> np.ndarray:
            features = (feature_values(inputs(side, group)) for group in groups)
            return np.array([[values[n] for n in names[side]] for values in features], dtype=float)

        fits[side] = _fit_side(matrix(sample), names[side]) | {"subjects": len(sample)}
        halves[side] = (matrix([g[0::2] for g in sample]), matrix([g[1::2] for g in sample]))

    max_d = min(min(len(names[side]), fits[side]["subjects"] - 1) for side in SIDES)
    candidates = [d for d in SWEEP if d <= max_d]
    if not candidates:
        raise ValueError(f"{season} supports at most {max_d} dimensions")
    sweeps = {
        side: _sweep(fits[side], halves[side][0], halves[side][1], candidates) for side in SIDES
    }
    best = max(entry["top1"] for entry in sweeps["player"])
    d = min(entry["d"] for entry in sweeps["player"] if entry["top1"] == best)
    selection = {
        "d": d,
        "rule": "smallest d with maximal player odd/even split-half top1",
        "best_top1": best,
        "candidates": candidates,
    }

    models = []
    for side in SIDES:
        fit = fits[side]
        cumulative = np.cumsum(fit["ratio"])
        models.append(
            {
                "season": season,
                "side": side,
                "features": list(names[side]),
                "means": fit["means"].tolist(),
                "scales": fit["scales"].tolist(),
                "components": [
                    [0.0 if w == 0 else w for w in row] for row in fit["axes"][:d].tolist()
                ],
                "dimensions": d,
                "diagnostics": {
                    "fit_subjects": fit["subjects"],
                    "constant_features": fit["constant"],
                    "explained_variance_ratio": fit["ratio"][: max(candidates)].tolist(),
                    "components_for_85pct": _components_for(cumulative, 0.85),
                    "components_for_90pct": _components_for(cumulative, 0.90),
                    "max_d": max_d,
                    "sweep": sweeps[side],
                    "selection": selection,
                    "thresholds": limits,
                    "break_dates": list(break_dates),
                    "profiles": {},
                },
            }
        )

    profiles = []
    for model in models:
        side = model["side"]
        kind = "player" if side == "player" else "team"
        for entity, found in subjects[side].items():
            for window, chosen in _windows(found, break_dates).items():
                if not chosen or not _meets(chosen, limits["emit"][kind][window]):
                    continue
                raw = feature_values(inputs(side, chosen))
                z = standardize(raw, model)
                profiles.append(
                    {
                        "season": season,
                        "entity_type": kind,
                        "entity_id": entity,
                        "team_id": chosen[-1]["team_id"] if side == "player" else entity,
                        "side": side,
                        "window": window,
                        "minutes": float(sum(row["minutes"] for row in chosen)),
                        "games": len(chosen),
                        "vector": project_scores(z, model),
                        "z_features": z,
                        "raw_features": {n: raw[n] for n in model["features"]},
                    }
                )
                counts = model["diagnostics"]["profiles"]
                counts[window] = counts.get(window, 0) + 1
    profiles.sort(key=lambda p: (p["side"], p["window"], p["entity_type"], p["entity_id"]))
    return models, profiles
