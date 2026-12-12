from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from app.core.config import get_settings
from app.services.analyst_intent import asks_three_volume, change_after_break, compares_results
from app.services.analyst_stat_metrics import METRICS, RADAR_METRICS, CohortMetric, measure
from app.services.analyst_stat_windows import populations
from app.services.evidence_contracts import CohortCall, StatWindow, ToolResult
from app.services.query_comparison_specs import MONTH_NAMES, ComparisonFilters
from app.services.query_comparisons import all_star_break
from app.services.query_operations import names_three_point_attempt_share, normalize_text

if TYPE_CHECKING:
    from app.services.analyst_tools import AnalystTools

_SCOPE_FIELDS = (
    "season_type",
    "opponent_id",
    "home_away",
    "game_result",
    "date_start",
    "date_end",
)
_LABELS = {
    "first_last": ("first appearances", "last appearances"),
    "all_star": ("before the All-Star break", "after the All-Star break"),
    "home_away": ("away", "home"),
    "wins_losses": ("losses", "wins"),
    "opponents": ("scoped season", "against the selected opponents"),
}

_SPLIT_BY_GROUP = {"window": "first_last", "all_star": "all_star", "home_away": "home_away"}


def available_metrics(tools: AnalystTools) -> dict[str, CohortMetric]:
    scope = tools.scope
    assert scope is not None
    comparison = scope.comparison
    question = normalize_text(tools.question)
    volume = asks_three_volume(question)
    stat = scope.stat or (comparison.stat if comparison else None)
    if stat and not (volume and stat == "three_point_percentage"):
        if stat == "three_point_percentage":
            return {"fg3_pct": METRICS["fg3_pct"]}
        return {}
    if scope.aggregation == "total" or (comparison and comparison.aggregation == "total"):
        return {}
    hidden = re.search(
        r"\b(?:hid(?:e|es|den)|masks?|misses|less obvious than|beneath|beyond)\b", question
    )
    requested = None if hidden else scope.metric
    if not requested and re.search(r"\b(?:scored?|score more|scoring)\b", question) and not hidden:
        requested = "points"
    if (
        names_three_point_attempt_share(question)
        or volume
        or re.search(r"\b(?:(?:three|3) point attempts?|3pa)\b", question)
    ):
        requested = "three_pointers_attempted"
    if requested == "three_pointers_made":
        return {}
    if requested is None:
        return METRICS | RADAR_METRICS if get_settings().analyst_radar_enabled else METRICS
    selected = {key: metric for key, metric in METRICS.items() if metric.numerator == requested}
    if selected and requested not in {"minutes", "three_pointers_attempted"} and scope.player_ids:
        selected["minutes_per_game"] = METRICS["minutes_per_game"]
    return selected


def _unsupported(message: str) -> ToolResult:
    return ToolResult(status="unsupported_metric_or_scope", message=message)


def _requested_split(tools: AnalystTools, call: CohortCall) -> str | None:
    scope = tools.scope
    assert scope is not None
    spec = scope.comparison
    if spec is not None:
        if comparison_split(tools) != call.split:
            return "The call cannot replace the comparison axis the user named."
        if spec.filters.window is not None:
            return "A shared appearance or game window cannot be widened for exploration."
        if call.split == "first_last":
            windows = [group.window for group in spec.groups]
            if len(windows) != 2 or any(window is None for window in windows):
                return "This comparison needs exactly a first and last appearance window."
            if {(window.position, window.count) for window in windows if window} != {
                ("first", call.baseline_window.value),
                ("last", call.target_window.value),
            }:
                return "The call must retain both window counts the user named."
    q = normalize_text(tools.question)
    if re.search(r"\bhome\b", q) and re.search(r"\b(?:away|road)\b", q):
        if call.split != "home_away":
            return "The user requested a home/away comparison."
    if compares_results(q):
        if call.split != "wins_losses":
            return "The user requested a wins/losses comparison."
    if _implicit_all_star(q) and call.split != "all_star":
        return "Keep the requested All-Star baseline."
    if "all star" in q and re.search(r"\bbefore\b", q) and re.search(r"\bafter\b", q):
        if call.split != "all_star":
            return "The user requested an All-Star comparison."
    return None


def comparison_split(tools: AnalystTools) -> str | None:
    spec = tools.scope.comparison if tools.scope else None
    if spec is not None:
        kinds = {group.kind for group in spec.groups}
        return _SPLIT_BY_GROUP.get(kinds.pop()) if len(kinds) == 1 else None
    question = normalize_text(tools.question)
    if _implicit_all_star(question):
        return "all_star"
    if compares_results(question):
        return "wins_losses"
    return None


def _implicit_all_star(q: str) -> bool:
    if not change_after_break(q):
        return False
    extra_bounds = (
        r"\b(?:before|since|until|through|between|today|yesterday|recent|last|first)\b"
        r"|\b20\d{2} \d{2} \d{2}\b"
    )
    return not re.search(extra_bounds, q) and not any(
        re.search(rf"\b{month}\b", q) for month in MONTH_NAMES
    )


def _asks_only_for_shot_share(question: str) -> bool:
    question = normalize_text(question)
    return names_three_point_attempt_share(question) and not re.search(
        r"\b(?:per|volume|minutes?|pace|how often|how many"
        r"|shot mix|shot selection|and|also|too|why)\b",
        question,
    )


def _label(window: StatWindow) -> str:
    if isinstance(window.value, tuple):
        return " through ".join(window.value)
    if isinstance(window.value, int):
        return f"{window.type.removesuffix('_n')} {window.value}"
    return {
        "pre_asb": "before the All-Star break",
        "post_asb": "after the All-Star break",
        "season": "scoped season",
    }[window.type]


async def compare_cohorts(
    tools: AnalystTools, call: CohortCall, *, regular_only: bool = False
) -> ToolResult:
    scope = tools.scope
    assert scope is not None
    if regular_only:
        if scope.season_type not in {None, "regular"}:
            return _unsupported("Only regular-season profiles are available.")
        scope = scope.model_copy(update={"season_type": "regular"})
    if (
        call.entity_type == "lineup"
        or call.baseline_window.type == "league_avg"
        or call.opponent_filter.archetype_label
    ):
        return _unsupported("This archive lacks verified lineups, league averages and archetypes.")
    if scope.player_ids and (
        call.entity_type != "player" or int(call.entity_id) not in scope.player_ids
    ):
        return _unsupported("The comparison must retain the user's player scope.")
    if call.entity_type == "team" and (
        call.entity_id != "NYK"
        or call.min_sample.minutes
        or any(key == "minutes_per_game" or key.endswith("_per_36") for key in call.metrics)
    ):
        return _unsupported("Use NYK with team games or shot shares, not player minutes.")
    if tools.different and (
        call.entity_type != "player"
        or f"player:{call.entity_id}" in tools.state.get("last_subjects", ())
    ):
        return _unsupported("The user asked for a different player.")
    allowed_metrics = available_metrics(tools)
    if any(key not in allowed_metrics for key in call.metrics):
        return _unsupported("The comparison must retain the user's measure and aggregation.")
    if scope.periods or scope.relative_game_count:
        return _unsupported("Period scopes and single first/last windows cannot be widened.")
    mismatch = _requested_split(tools, call)
    if mismatch:
        return _unsupported(mismatch)
    required = (
        len(scope.player_ids) == 1
        and comparison_split(tools) == call.split
        and len(allowed_metrics) <= 3
        and not _asks_only_for_shot_share(tools.question)
    )
    metrics = allowed_metrics if required else {key: allowed_metrics[key] for key in call.metrics}
    if _asks_only_for_shot_share(tools.question):
        metrics = {"3pa_rate": METRICS["3pa_rate"]}
    parent = {field: getattr(scope, field) for field in _SCOPE_FIELDS}
    archive = [
        game
        for game in tools.games
        if game.status == "final" and "NYK" in (game.home_team_id, game.away_team_id)
    ]
    parent_filters = ComparisonFilters(**parent)
    parent_ids = {game.id for game in archive if parent_filters.admits(game)}
    if scope.game_ids and (not any(parent.values()) or set(scope.game_ids) != parent_ids):
        return _unsupported("Pinned game IDs cannot be replaced by a broader cohort population.")
    if call.split == "wins_losses" and parent["game_result"]:
        q = normalize_text(tools.question)
        if not compares_results(q):
            return _unsupported("A pinned result cannot be widened to wins and losses.")
        parent["game_result"] = None
    if call.split == "home_away" and parent["home_away"]:
        return _unsupported("A pinned venue cannot be widened to home and away.")
    _, after = all_star_break(archive) if call.split == "all_star" else (None, None)
    if (
        call.split == "all_star"
        and _implicit_all_star(normalize_text(tools.question))
        and parent["date_start"] == after
        and parent["date_end"] is None
    ):
        parent["date_start"] = None
    filters = ComparisonFilters(**parent)
    pair = await populations(tools, call, filters, archive)
    if isinstance(pair, ToolResult):
        return pair
    labels = _LABELS.get(call.split) or (_label(call.baseline_window), _label(call.target_window))
    if call.entity_type == "team":
        labels = tuple(label.replace("appearances", "games") for label in labels)
    return await measure(tools, call, pair, filters, metrics, (labels[0], labels[1]))


def _comparison_values(
    values: dict[str, Any], groups: tuple[str, str] | None, unit: str = ""
) -> str:
    baseline = f"{values['baseline_value']:.2f}".rstrip("0").rstrip(".") + unit
    current = f"{values['target_value']:.2f}".rstrip("0").rstrip(".") + unit
    if groups is not None:
        before, after = groups
        return f"were {baseline} {before} versus {current} {after}"
    if values["baseline_value"] == values["target_value"]:
        return f"stayed at {baseline}"
    return f"went from {baseline} to {current}"


def _shot_mix_text(values: dict[str, dict[str, Any]], groups: tuple[str, str] | None) -> str:
    volume = values["3pa_per_game"]
    rate = values["3pa_per_36"]
    share = values["3pa_rate"]
    text = (
        f"three-point attempts per appearance {_comparison_values(volume, groups)}. "
        f"Per 36 minutes, attempts {_comparison_values(rate, groups)}. "
        f"Three-point attempts as a share of all shots {_comparison_values(share, groups, '%')}."
    )
    raw_delta = volume["delta"]
    rate_delta = rate["delta"]
    share_delta = share["delta"]
    if groups is not None:
        if raw_delta and not rate_delta and not share_delta:
            text += " The volume difference disappears per 36 minutes. Shot mix was unchanged."
        elif raw_delta * rate_delta > 0 and raw_delta * share_delta > 0:
            more = groups[1] if raw_delta > 0 else groups[0]
            text += f" He took more threes {more}, both per game and per 36 minutes."
        total_shot_delta = (
            share["denominator_value"] * share["baseline_sample_size"]
            - share["baseline_denominator"] * share["sample_size_games"]
        )
        if share_delta * total_shot_delta < 0 and raw_delta * share_delta <= 0:
            higher_share = groups[1] if share_delta > 0 else groups[0]
            text += (
                f" Threes were a bigger share {higher_share} even without more three-point "
                "attempts per appearance. "
                f"He took fewer shots overall per appearance {higher_share}."
            )
        return text
    if raw_delta < 0 and rate_delta >= 0:
        text += " The per-game drop did not carry over per 36 minutes."
    elif (
        raw_delta < 0
        and rate_delta < 0
        and (rate_delta * volume["baseline_value"] > raw_delta * rate["baseline_value"])
    ):
        text += " The drop was smaller in relative terms per 36 minutes."
    elif raw_delta > 0 and rate_delta <= 0:
        text += " The per-game increase did not carry over per 36 minutes."
    if raw_delta < 0 and share_delta >= 0:
        text += " Fewer attempts per game did not mean a smaller share of threes."
    elif raw_delta < 0 and rate_delta < 0 and share_delta < 0:
        text += " The decline shows up both per 36 minutes and as a share of attempts."
    elif raw_delta > 0 and share_delta <= 0:
        text += " More attempts per game did not mean a larger share of threes."
    elif raw_delta > 0 and rate_delta > 0 and share_delta > 0:
        text += " The increase shows up both per 36 minutes and as a share of attempts."
    return text


def _comparison_text(
    name: str, split: str, scope: dict[str, Any], values: dict[str, dict[str, Any]], minimum: int
) -> str:
    first = next(iter(values.values()))
    n, m = first["baseline_sample_size"], first["sample_size_games"]
    phase = {
        "regular": "regular-season ",
        "playoffs": "playoff ",
        "combined": "regular-season and playoff ",
        "play_in": "play-in ",
    }.get(scope.get("season_type", ""), "")
    before, after = _LABELS[split]
    if split == "first_last":
        groups = f"first {n} and last {m} {phase}appearances"
    elif split == "wins_losses":
        groups = f"{n} {phase}appearances in losses and {m} in wins"
    else:
        groups = f"{n} {phase}appearances {before} and {m} {after}"
    if opponent := scope.get("opponent_id"):
        groups += f" against {opponent}"
    start, end = scope.get("date_start"), scope.get("date_end")
    if start and end:
        groups += f" from {start} through {end}"
    elif start:
        groups += f" on or after {start}"
    elif end:
        groups += f" through {end}"
    scope_text = f"For {name}'s {groups}, "
    group_labels = {
        "home_away": ("away", "at home"),
        "wins_losses": ("in losses", "in wins"),
    }.get(split)
    if split == "all_star" and set(values) == {"points_per_game", "3pa_rate"}:
        scoring, mix = values["points_per_game"], values["3pa_rate"]
        return (
            f"{name} stands out. His scoring {_comparison_values(scoring, None)} points a game, "
            f"but the share of his shots that were threes {_comparison_values(mix, None, '%')}. "
            f"That's {n} regular-season games before the All-Star break and {m} after. "
            "I compared Knicks whose scoring moved by less than a point per game, with at least "
            "5 games, 100 minutes and 25 shots on each side."
        )
    if split == "all_star" and set(values) == {"minutes_per_game"}:
        minutes = values["minutes_per_game"]
        return (
            f"{name}'s minutes per game {_comparison_values(minutes, None)} "
            f"({n} {phase}games before the All-Star break, {m} after)."
            + (" That's a small sample." if minutes["low_sample_warning"] else "")
        )
    if set(values) == {"3pa_rate", "3pa_per_game", "3pa_per_36"}:
        text = scope_text + _shot_mix_text(values, group_labels)
    elif len(values) == 1 and (accuracy := values.get("fg3_pct")) is not None:
        text = (
            scope_text + f"three-point accuracy {_comparison_values(accuracy, group_labels, '%')}."
        )
    elif len(values) == 1 and (share := values.get("3pa_rate")) is not None:
        text = scope_text + (
            "three-point attempts as a share of all shots "
            f"{_comparison_values(share, group_labels, '%')}."
        )
    else:
        measures = [
            f"{METRICS[key].name.lower()} {_comparison_values(value, group_labels)}"
            for key, value in values.items()
        ]
        text = scope_text + measures[0] + "."
        for sentence in measures[1:]:
            text += " " + sentence.capitalize() + "."
        if group_labels is None and min(n, m) >= minimum:
            for key in ("points", "assists"):
                per_game, rate = values.get(f"{key}_per_game"), values.get(f"{key}_per_36")
                if (
                    per_game
                    and rate
                    and per_game["delta"]
                    and per_game["delta"] * rate["delta"] <= 0
                ):
                    text += " The per-game change did not carry over per 36 minutes."
    if min(n, m) < minimum:
        return text + " At least one group has too few appearances to establish a lasting change."
    if any(v["low_sample_warning"] for v in values.values()):
        return text + " There is too little playing time or shot volume to call this a change."
    return text


def verified_cohort_answer(tools: AnalystTools, result: ToolResult) -> str | None:
    cohort = result.scope.get("cohort")
    if not cohort or result.status != "ok" or not result.claims:
        return None
    split = cohort["split"]
    if split not in {"first_last", "all_star", "home_away", "wins_losses"}:
        return None
    first = result.claims[0]
    if not first.subject_id or not first.subject_id.startswith("player:"):
        return None
    values = {}
    for claim in result.claims:
        key = claim.metric_id.removeprefix("cohort:")
        if (
            key not in METRICS
            or not isinstance(claim.value, dict)
            or claim.subject_id != first.subject_id
            or claim.game_ids != first.game_ids
        ):
            return None
        values[key] = claim.value
    player_id = int(first.subject_id.partition(":")[2])
    name = next(p.full_name for _, p in tools.rows if p.id == player_id)
    return _comparison_text(name, split, cohort["scope"], values, cohort["min_sample"]["games"])
