from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.conversation.measure_calculation import (
    METRIC_LABELS,
    Population,
    final_games,
    sample_label,
)
from app.conversation.measure_request import Measure, mode_for
from app.services.analyst_player_stats import (
    METRICS,
    complete_appearances,
    leaderboard,
    player_threshold,
)
from app.services.analyst_tools import AnalystTools
from app.services.evidence_contracts import VerifiedClaim
from app.services.query_operations import normalize_text
from app.services.query_resolution import ResolvedQuery
from app.services.season_scope import PHASE_LABELS


@dataclass(frozen=True)
class Ranking:
    claims: list[VerifiedClaim]
    scope: ResolvedQuery
    memory: dict[str, Any]
    leader: str | None


def rank(
    tools: AnalystTools,
    base: ResolvedQuery,
    prior: ResolvedQuery | None,
    old: dict[str, Any],
    named: tuple[Measure, ...],
) -> Ranking | None:
    scope = tools.scope
    assert scope is not None
    candidates = [m for m in named if m.key != "games"]
    if len(candidates) > 1 or scope.comparison:
        return None
    if candidates and candidates[0].mode == "percentage":
        return None
    metric = candidates[0].key if candidates else old.get("metric") or scope.metric
    if metric == "three_pointers":
        metric = "three_pointers_made"
    if metric not in METRICS:
        return None
    requested = mode_for(normalize_text(tools.question))
    mode = requested or scope.aggregation or "total"
    ranking = base.model_copy(
        update={
            "operation": "player_leaderboard",
            "player_ids": [],
            "metric": metric,
            "aggregation": mode,
        }
    )
    # A missing row for another contender can change the winner just as easily
    # as a missing row for the apparent leader. Reconciled games omit DNPs.
    games = final_games(tools, ranking)
    if not games:
        return None
    required = {game.id for game in games if not complete_appearances(tools, game)}
    if required:
        pool = {game.id for game in games}
        counts: dict[int, int] = {}
        for row, _ in tools.rows:
            if row.game_id in pool:
                counts[row.player_id] = counts.get(row.player_id, 0) + (row.game_id in required)
        missing = sum(len(required) - count for count in counts.values())
        if missing:
            claim = tools.claim(
                subject="team:NYK",
                metric="player_box_coverage",
                value=missing,
                unit="missing player box scores",
                games=games,
                evidence=[tools.receipt(game) for game in games],
                statement="I can't verify the leader because player box scores are missing.",
                scope=ranking,
                sample=len(games),
                denominator=None,
            )
            return Ranking([claim], ranking, {}, None)
    selected = ranking.model_copy(update={"game_ids": [game.id for game in games]})
    result = leaderboard(tools, selected, mode)
    if not result.claims:
        return None
    ids = []
    claims = []
    names = []
    label = METRIC_LABELS.get(metric, metric.replace("_", " "))
    phase = PHASE_LABELS.get(base.season_type or "", "archive")
    for claim in result.claims:
        value = claim.value
        if not isinstance(value, dict) or not claim.subject_id:
            return None
        ids.append(int(claim.subject_id.partition(":")[2]))
        names.append(value["name"])
        count = sample_label(claim.sample_size or 0, True)
        if "average" in value:
            measured = f"{value['average']:.1f} {label} per game"
        else:
            unit = f"total {label}" if requested == "total" else label
            measured = f"{value['total']:g} {unit}"
        action = "tied for the Knicks lead" if len(result.claims) > 1 else "led the Knicks"
        qualifiers = [f"in the {phase}"]
        if base.opponent_id:
            qualifiers.append(f"against {base.opponent_id}")
        if base.home_away:
            qualifiers.append("at home" if base.home_away == "home" else "away")
        if base.game_result:
            qualifiers.append("in wins" if base.game_result == "W" else "in losses")
        if base.date_start:
            qualifiers.append(f"from {base.date_start}")
        if base.date_end and base.date_end != base.date_start:
            qualifiers.append(f"through {base.date_end}")
        if base.relative_game_count:
            qualifiers.append(
                f"over the {base.relative_game_position} {base.relative_game_count} games"
            )
        where = " ".join(qualifiers)
        statement = (
            f"{value['name']} {action} with {measured} {where} ({tools.release.season}; {count})."
        )
        claims.append(claim.model_copy(update={"statement": statement}))
    statements = [c.statement for c in claims]
    if (
        old.get("metric") == metric
        and old.get("mode") != mode
        and prior
        and all(
            getattr(base, key) == getattr(prior, key)
            for key in (
                "season_type",
                "date_start",
                "date_end",
                "opponent_id",
                "home_away",
                "game_result",
                "relative_game_count",
                "relative_game_position",
            )
        )
    ):
        text = " ".join([*old["statements"], claims[0].statement])
        claims[0] = claims[0].model_copy(update={"statement": text})
    return Ranking(
        claims,
        ranking.model_copy(update={"player_ids": ids}),
        {"metric": metric, "mode": mode, "statements": statements},
        names[0] if len(names) == 1 else None,
    )


def qualifying_population(
    tools: AnalystTools, prior: ResolvedQuery, target: ResolvedQuery
) -> Population | None:
    if len(prior.player_ids) != 1 or not prior.threshold:
        return None
    result = player_threshold(tools, prior)
    if len(result.claims) != 1:
        return None
    claim = result.claims[0]
    name = next(p.full_name for _, p in tools.rows if p.id == prior.player_ids[0])
    metric = claim.eligibility["metric"].replace("_", " ")
    cohort = f"when {name} recorded {prior.threshold.describe(metric)}"
    return Population(
        cohort,
        target,
        frozenset(claim.eligibility["qualifying_game_ids"]),
        claim.claim_id,
    )
