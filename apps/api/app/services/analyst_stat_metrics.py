"""Basketball metric definitions and exact comparisons over two verified populations."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from app.models.box_score import PlayerGameStat, TeamGameStat
from app.models.game import Game
from app.services.analyst_stat_windows import Stat, StatPopulations
from app.services.evidence_contracts import CohortCall, ToolResult
from app.services.query_comparison_specs import ComparisonFilters
from basketball_core.analytics.calculations import FREE_THROW_WEIGHT
from sqlalchemy import Float, cast, func, literal, select, union_all

if TYPE_CHECKING:
    from app.services.analyst_tools import AnalystTools

_METRIC_TYPES = {
    "appearances": "per_game",
    "minutes": "per_36",
    "field_goals_attempted": "share_rate",
    "three_pointers_attempted": "accuracy",
    "free_throws_attempted": "accuracy",
    "true_shooting_attempts": "efficiency",
}


@dataclass(frozen=True)
class CohortMetric:
    name: str
    numerator: str
    denominator: str
    scale: int
    confound_checks: tuple[str, ...]

    @property
    def formula(self) -> str:
        return f"sum({self.numerator}) / {self.denominator} * {self.scale}"

    @property
    def metric_type(self) -> str:
        if self.numerator == "field_goals_made":
            return "accuracy"
        if self.numerator == "effective_makes":
            return "efficiency"
        if self.numerator == "free_throws_attempted":
            return "attempt_rate"
        return _METRIC_TYPES[self.denominator]


METRICS = {
    "3pa_per_game": CohortMetric(
        "Three-point attempts per appearance",
        "three_pointers_attempted",
        "appearances",
        1,
        ("3pa_per_36", "3pa_rate"),
    ),
    "3pa_per_36": CohortMetric(
        "Three-point attempts per 36 minutes",
        "three_pointers_attempted",
        "minutes",
        36,
        ("3pa_rate",),
    ),
    "3pa_rate": CohortMetric(
        "Three-point attempt share",
        "three_pointers_attempted",
        "field_goals_attempted",
        100,
        (),
    ),
    "points_per_game": CohortMetric(
        "Points per appearance",
        "points",
        "appearances",
        1,
        ("points_per_36",),
    ),
    "points_per_36": CohortMetric("Points per 36 minutes", "points", "minutes", 36, ()),
    "minutes_per_game": CohortMetric("Minutes per appearance", "minutes", "appearances", 1, ()),
    "assists_per_game": CohortMetric(
        "Assists per appearance",
        "assists",
        "appearances",
        1,
        ("assists_per_36",),
    ),
    "assists_per_36": CohortMetric("Assists per 36 minutes", "assists", "minutes", 36, ()),
    "fg3_pct": CohortMetric(
        "Three-point percentage",
        "three_pointers_made",
        "three_pointers_attempted",
        100,
        ("3pa_rate",),
    ),
    **{
        f"{name}_per_game": CohortMetric(
            f"{name.capitalize()} per appearance", name, "appearances", 1, (f"{name}_per_36",)
        )
        for name in ("rebounds", "turnovers", "steals", "blocks")
    },
    **{
        f"{name}_per_36": CohortMetric(
            f"{name.capitalize()} per 36 minutes", name, "minutes", 36, ()
        )
        for name in ("rebounds", "turnovers", "steals", "blocks")
    },
}


RADAR_METRICS = {
    "fg_pct": CohortMetric(
        "Field goal percentage", "field_goals_made", "field_goals_attempted", 100, ()
    ),
    "ft_pct": CohortMetric(
        "Free throw percentage", "free_throws_made", "free_throws_attempted", 100, ()
    ),
    "ft_rate": CohortMetric(
        "Free throw attempts per 100 shots",
        "free_throws_attempted",
        "field_goals_attempted",
        100,
        (),
    ),
    "efg_pct": CohortMetric(
        "Effective field goal percentage",
        "effective_makes",
        "field_goals_attempted",
        100,
        ("3pa_rate",),
    ),
    "ts_pct": CohortMetric(
        "True shooting percentage", "points", "true_shooting_attempts", 100, ("efg_pct",)
    ),
}


async def summarize(
    tools: AnalystTools,
    groups: Mapping[str, Sequence[Stat]],
    player_id: int | None,
    metrics: dict[str, CohortMetric],
) -> dict[str, dict[str, Any]] | None:
    model = PlayerGameStat if player_id is not None else TeamGameStat
    columns = {m.numerator for m in metrics.values()} | {m.denominator for m in metrics.values()}
    columns.discard("appearances")
    if player_id is not None:
        columns.add("minutes")

    def total(key: str):
        if key == "effective_makes":
            return func.sum(model.field_goals_made + 0.5 * model.three_pointers_made)
        if key == "true_shooting_attempts":
            return 2.0 * (
                func.sum(model.field_goals_attempted)
                + FREE_THROW_WEIGHT * func.sum(model.free_throws_attempted)
            )
        return func.sum(getattr(model, key))

    def aggregate(side: str, rows: Sequence[Stat]):
        query = (
            select(
                literal(side).label("side"),
                func.count().label("appearances"),
                func.min(Game.game_date).label("start"),
                func.max(Game.game_date).label("end"),
                *(total(key).label(key) for key in sorted(columns)),
            )
            .select_from(model)
            .join(Game, Game.id == model.game_id)
            .where(
                model.release_id == tools.release.id,
                Game.release_id == tools.release.id,
                Game.status == "final",
                model.team_id == "NYK",
                model.id.in_([row.id for row in rows]),
            )
        )
        if player_id is not None:
            query = query.where(PlayerGameStat.player_id == player_id, PlayerGameStat.minutes > 0)
        return query

    totals = union_all(*(aggregate(key, rows) for key, rows in groups.items())).subquery()
    rates = [
        (
            cast(totals.c[m.numerator], Float) * m.scale / func.nullif(totals.c[m.denominator], 0)
        ).label(key)
        for key, m in metrics.items()
    ]
    result = await tools.db.execute(select(totals, *rates))
    by_side = {row["side"]: dict(row) for row in result.mappings()}
    if any(by_side[key]["appearances"] != len(rows) for key, rows in groups.items()):
        return None
    return by_side


async def measure(
    tools: AnalystTools,
    call: CohortCall,
    pair: StatPopulations,
    filters: ComparisonFilters,
    metrics: dict[str, CohortMetric],
    labels: tuple[str, str],
) -> ToolResult:
    scope = tools.scope
    assert scope is not None
    sides = await summarize(
        tools,
        {"baseline": pair.baseline, "target": pair.target},
        pair.player.id if pair.player else None,
        metrics,
    )
    if sides is None:
        return ToolResult(
            status="incomplete_coverage", message="Selected rows no longer match the archive."
        )
    baseline, current = groups = (sides["baseline"], sides["target"])
    evidence = pair.receipts(tools)
    games = list(pair.games.values())
    compact_scope = filters.model_dump(mode="json", exclude_none=True)
    eligibility: dict[str, Any] = {
        "cohort": {
            "split": call.split,
            "baseline_window": call.baseline_window.model_dump(mode="json", exclude_none=True),
            "target_window": call.target_window.model_dump(mode="json", exclude_none=True),
            "opponents": list(call.opponent_filter.team_ids),
            "min_sample": call.min_sample.model_dump(),
            "scope": compact_scope,
        }
    }
    effective_scope = scope.model_copy(
        update={**filters.model_dump(exclude={"window"}), "comparison": None, "game_ids": []}
    )
    name = pair.player.full_name if pair.player else "New York Knicks"
    basis = "appearance" if pair.player else "game"
    subject = f"{call.entity_type}:{call.entity_id}"
    floor = call.min_sample
    thin = any(
        group["appearances"] < floor.games or (floor.minutes and group["minutes"] < floor.minutes)
        for group in groups
    )
    claims, undefined = [], []
    for key, metric in metrics.items():
        if baseline[key] is None or current[key] is None:
            undefined.append(f"{metric.name} is undefined because a denominator is zero.")
            continue
        minimum = {
            "minutes": 90,
            "field_goals_attempted": 25,
            "three_pointers_attempted": 25,
            "free_throws_attempted": 25,
            "true_shooting_attempts": 50,
        }.get(metric.denominator, 0)
        low_sample = thin or any(group[metric.denominator] < minimum for group in groups)
        denominator_name = metric.denominator if metric.scale != 1 else basis + "s"
        value = {
            "baseline_value": round(baseline[key], 4),
            "target_value": round(current[key], 4),
            "delta": round(current[key] - baseline[key], 4),
            "baseline_sample_size": baseline["appearances"],
            "sample_size_games": current["appearances"],
            "denominator_name": denominator_name,
            "baseline_denominator": baseline[metric.denominator],
            "denominator_value": current[metric.denominator],
            "baseline_numerator": baseline[metric.numerator],
            "numerator": current[metric.numerator],
            "baseline_date_coverage": [str(baseline["start"]), str(baseline["end"])],
            "date_coverage": [str(current["start"]), str(current["end"])],
            "low_sample_warning": low_sample,
        }
        unit = {100: "percent", 36: "per 36 minutes", 1: f"per {basis}"}[metric.scale]
        if key == "ft_rate":
            unit = "per 100 field goal attempts"
        delta_unit = "percentage points" if unit == "percent" else unit
        label = metric.name.lower().replace("appearance", basis)
        statement = (
            f"{name}, {label}. {labels[0].capitalize()} {value['baseline_value']} {unit} "
            f"in {baseline['appearances']} {basis}s; {labels[1]} {value['target_value']} {unit} "
            f"in {current['appearances']} {basis}s; change {value['delta']:+g} {delta_unit}."
        )
        if call.baseline_window.type == "season" and filters.season_type == "regular":
            suffix = "%" if unit == "percent" else ""
            span = (
                f"in his last {current['appearances']} regular-season games"
                if (call.target_window.type == "last_n" and pair.player)
                else f"{labels[1]} ({current['appearances']} {basis}s)"
            )
            statement = (
                f"{name}'s {label} was {value['target_value']:.2f}{suffix} {span}, "
                f"compared with {value['baseline_value']:.2f}{suffix} across all "
                f"{baseline['appearances']} regular-season {basis}s in {tools.season}."
            )
            if key == "ft_rate":
                statement = (
                    f"{name} took {value['target_value']:.2f} free throws per 100 shots {span}. "
                    f"His {tools.season} regular-season rate was {value['baseline_value']:.2f} "
                    f"across {baseline['appearances']} games, including that stretch."
                )
        elif call.baseline_window.type == "season":
            statement += " The full season includes those games."
        if len(call.opponent_filter.team_ids) > 1:
            statement += " Opponents: " + ", ".join(call.opponent_filter.team_ids) + "."
        if low_sample:
            statement += " That's too small a sample to call a trend."
        claims.append(
            tools.claim(
                subject=subject,
                metric=f"cohort:{key}",
                value=value,
                unit=unit,
                games=games,
                evidence=evidence,
                statement=statement,
                scope=effective_scope,
                sample=len(games),
                denominator=None,
                eligibility=eligibility,
                limitations=pair.limitations,
            )
        )
    return ToolResult(
        status="incomplete_coverage" if undefined else "ok",
        message=" ".join(undefined) if undefined else "Compared two scoped populations.",
        claims=claims,
        evidence=evidence,
        scope={"release": tools.release.version, "cohort": eligibility["cohort"]},
    )
