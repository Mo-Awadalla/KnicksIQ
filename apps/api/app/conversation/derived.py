"""Bind a requested basketball calculation to the same measures and games as a box score."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from app.conversation.cohorts import Filter, cohort_groups
from app.conversation.derived_rates import Calculation, rates
from app.conversation.measure_calculation import Population
from app.conversation.measure_rankings import qualifying_population
from app.conversation.measure_request import (
    COUNTS,
    SHOTS,
    Measure,
    MeasureSet,
    measures_in,
    previous_set,
    refers,
    switch_mode,
)
from app.conversation.measure_sets import (
    _anchor,
    _axes,
    _base,
    _current_scope,
    _populations,
)
from app.conversation.persona import definition
from app.conversation.publication import PublishedClaim
from app.conversation.result_values import Answer
from app.services.analyst_citations import requested_sources
from app.services.analyst_dispatch import season_matches
from app.services.analyst_team_splits import threshold_count
from app.services.analyst_tools import AnalystTools
from app.services.query_operations import (
    RANKING_OPERATIONS,
    names_three_point_attempt_share,
    normalize_text,
    player_stat,
)
from app.services.query_resolution import ResolvedQuery
from app.services.season_scope import explicit_phase, phase_only, resets_season

_PER_36 = re.compile(r"\bper ?36(?: (?:min(?:ute)?s?))?\b")
_TEAM = r"(?:knicks|nyk|team|our)"
_SHARE = re.compile(
    rf"\b(?:share|fraction|proportion|percent(?:age)?|pct) of (?:all |the |total )*{_TEAM}\b"
    rf"|\b{_TEAM} (?:s )?(?:\w+ )?share\b"
)
_LEAGUE = re.compile(r"\b(?:league|nba)(?: s)? (?:average|avg|rate|wide)\b")
_COMPARISON = re.compile(
    rf"\b(?:above|below|than|vs|versus|relative to|stack up (?:to|with)|"
    rf"compar\w* (?:to|with)|against) (?:the )?{_TEAM}\b"
    rf"|^(?:and|what about|how about) (?:the )?{_TEAM} (?:s )?(?:average|avg)\b"
)
_RATIO = re.compile(
    rf"\b(?:{COUNTS['assists']}|{COUNTS['steals']}) "
    rf"(?:(?:to|per) (?:{COUNTS['turnovers']})|(?:{COUNTS['turnovers']}) ratio)\b"
)
_REFERENCE = re.compile(r"\b(?:that|it|the same|those|these|both)\b")
_OPINION = re.compile(
    r"\b(?:why|should|would|opinion|think|feel|believe|good enough|worry|trust|"
    r"overrated|underrated|how good|matter|explain|meaning|mean|define|worth|trade|"
    r"defense|offense|role|fit|rotation|hypothetical|what if|take on)\b"
)
_COUNTS = COUNTS.keys() - {"record", "games", "margin", "points_allowed", "minutes"}
_ADVANCED = {"true_shooting_percentage", "effective_field_goal_percentage"}


def _wording(question: str) -> str:
    q = normalize_text(question.replace("/", " per ").replace("%", " percentage "))
    q = re.sub(r"\b(?:percentage|percent|pct) points?\b", "", q)
    q = re.sub(r"\bast(?:s)?\b", "assists", q)
    q = re.sub(r"\bstls?\b", "steals", q)
    q = re.sub(r"\brebs?\b", "rebounds", q)
    q = re.sub(r"\b3pts?\b", "three point", q)
    return re.sub(r"\b(per|to) to\b", r"\1 turnover", q)


def _operation(q: str, saved: dict[str, Any]) -> str | None:
    if _OPINION.search(q) or names_three_point_attempt_share(q):
        return None
    if _PER_36.search(q):
        return "per36"
    if re.search(r"\bper (?:100(?: possessions?)?|possession)\b", q):
        return "possession"
    if _RATIO.search(q):
        return "ratio"
    if _SHARE.search(q):
        return "combined_share" if re.search(r"\b(?:combin\w*|together)\b", q) else "share"
    if _LEAGUE.search(q) or re.search(r"\b(?:vs|to|with|above|below) (?:the )?(?:nba|league)\b", q):
        return "league"
    if _COMPARISON.search(q):
        return "team"
    if previous := saved.get("derived"):
        if (
            previous == "per36"
            and re.match(r"^(?:the )?same\b", q)
            and not re.search(r"\b(?:total|per game|average)\b", q)
        ):
            return previous
        if phase_only(q) or (
            re.fullmatch(r"(?:and|how about|what about|now) (?:\w+ ?){1,5}", q)
            and not measures_in(q)
            and not re.search(r"\b(?:averages?|totals?|per game|stats?|lineup|roster|play)\b", q)
        ):
            return previous
    return None


def _measurements(q: str, kind: str, old: MeasureSet) -> tuple[Measure, ...]:
    if kind in {"team", "league"}:
        stat = player_stat(q)
        if re.search(r"\bts(?: percentage| pct)?\b", q):
            stat = "true_shooting_percentage"
        if re.search(r"\befg(?: percentage| pct)?\b", q):
            stat = "effective_field_goal_percentage"
        if stat in _ADVANCED:
            return (Measure(key=stat, mode="percentage"),)
        named = measures_in(q)
        return tuple(
            dict.fromkeys(
                Measure(key=m.key, mode="percentage")
                for m in named or old.measures
                if m.key in _ADVANCED or m.key in SHOTS and m.mode == "percentage"
            )
        )
    if kind == "ratio":
        if match := _RATIO.search(q):
            return switch_mode(measures_in(match[0]), "total")
        return old.measures
    # Neither the 36-minute unit nor "percentage of" names another measure.
    text = _PER_36.sub("", q) if kind == "per36" else _SHARE.sub("", q)
    named = measures_in(text) or old.measures
    return switch_mode(
        tuple(m for m in named if (m.key in _COUNTS or m.key in SHOTS and m.mode != "percentage")),
        "total",
    )


def _prior(saved: dict[str, Any], q: str) -> ResolvedQuery | None:
    scope = saved.get("scope", {})
    if (
        scope.get("intent")
        and scope.get("data_version") == saved.get("release")
        and (refers(q) or phase_only(q) or _REFERENCE.search(q))
    ):
        return ResolvedQuery.model_validate(scope)
    return None


def _request(question: str, saved: dict[str, Any]) -> Calculation | None:
    q = _wording(question)
    kind = _operation(q, saved)
    if not kind or definition(question):
        return None
    previous = _prior(saved, q)
    old = previous_set(previous, saved) if previous else MeasureSet(measures=())
    measures = _measurements(q, kind, old)
    if not measures and kind in {"team", "league"}:
        return None
    above = bool(re.search(r"\b(?:higher|above)\b", q))
    below = bool(re.search(r"\b(?:lower|below)\b", q))
    direction = above if above != below and re.match(r"(?:is|are|was|were|did|does) ", q) else None
    return Calculation(kind, measures, direction)


def derived_request(question: str, saved: dict[str, Any]) -> bool:
    """Route numeric requests before opinion handling, including short unit changes."""
    return _request(question, saved) is not None


def _limit(message: str) -> Answer:
    return Answer(PublishedClaim(authority="derived-limit:" + message, text=message), {"scope": {}})


def _selected(populations: list[Population], memory: dict[str, Any]) -> list[Population]:
    if memory.get("kind") == "filter":
        return [
            replace(pop, label="in qualifying games", selection=frozenset(memory["ids"]))
            for pop in populations
        ]
    if memory.get("kind") in {"game", "month"}:
        return [
            replace(pop, label=label, selection=frozenset(ids))
            for pop in populations
            for label, ids in memory["groups"].items()
        ]
    return populations


async def derived_answer(tools: AnalystTools, saved: dict[str, Any]) -> Answer | None:
    if saved.get("release") != tools.release.version:
        saved = {}
    calc = _request(tools.question, saved)
    if not calc or not season_matches(tools):
        return None
    scope = tools.scope
    assert scope is not None
    if scope.operation_reason or scope.clarification_reason not in {None, "ambiguous_metric"}:
        return None
    if calc.kind == "possession":
        return _limit("I can't verify the possession count needed for a rate per 100 possessions.")
    if requested_sources(tools.question):
        return None
    q = _wording(tools.question)
    if (
        scope.periods
        or scope.threshold
        or scope.operation in RANKING_OPERATIONS
        or scope.operation == "player_leaderboard"
        or scope.comparison
        and (
            scope.comparison.filters.window
            or any(
                g.kind not in {"season_phase", "home_away", "opponent"}
                for g in scope.comparison.groups
            )
        )
        or re.search(r"\b(?:lineups?|on court|off court|clutch|bench|starters?|garbage time)\b", q)
    ):
        return _limit("I can't verify that rate for this split.")
    prior = _prior(saved, q)
    old = previous_set(prior, saved) if prior else MeasureSet(measures=())
    if not calc.measures:
        return _limit("Which counting stat should I use for that rate?")
    axes = _axes(q, scope, calc.measures, old)
    if (scope.relative_game_count and axes) or (len(scope.team_ids) > 1 and "opponent" not in axes):
        return _limit("Which group of games should I use for that rate?")
    # In a share or benchmark the team is the denominator, not a subject change.
    if (
        prior
        and not scope.player_ids
        and prior.player_ids
        and calc.kind in {"team", "share", "combined_share"}
    ):
        scope = scope.model_copy(update={"player_ids": prior.player_ids})
    # A season reset clears inherited filters, not an explicit venue/result in this question.
    base = _current_scope(q, scope, prior, axes) if prior or axes else _base(scope)
    if resets_season(q) and not axes:
        base = _base(scope).model_copy(update={"player_ids": base.player_ids})
    if prior and re.fullmatch(rf"(?:and|what about|how about|now) (?:for )?(?:the )?{_TEAM}", q):
        base = base.model_copy(update={"player_ids": [], "operation": None})
    if not base.player_ids and (
        calc.kind in {"per36", "share", "combined_share", "team"}
        or not (prior or re.search(rf"\b{_TEAM}\b", q))
    ):
        return _limit("Which Knicks player should I use for that calculation?")
    if calc.kind == "combined_share" and base.player_window and len(base.player_ids) > 1:
        return _limit("Which Knicks games should I use for their combined share?")
    if len(base.player_ids) > 1 and re.search(r"\b(?:he|him|his)\b", q):
        return _limit("Which player do you mean?")
    opponents = old.opponents
    if "opponent" in axes and scope.comparison:
        opponents = tuple(g.opponent_id for g in scope.comparison.groups if g.opponent_id)
    spec = MeasureSet(measures=calc.measures, axes=axes, opponents=opponents)
    memory = saved.get("game_selection") if prior and not explicit_phase(q) else None
    if prior and prior.threshold and _REFERENCE.search(q) and not explicit_phase(q):
        # Re-select the verified cohort. An empty match is not an unrestricted game list.
        if prior.operation == "score_threshold":
            pool = tools.considered_games(prior)
            match = threshold_count(tools, prior, pool).claims[0]
            memory = {"kind": "filter", "ids": match.game_ids, "pool": [g.id for g in pool]}
        else:
            qualifying = qualifying_population(tools, prior, base)
            if qualifying is None or qualifying.selection is None:
                return _limit("I can't verify which games met that cutoff.")
            memory = {"kind": "game", "groups": {qualifying.label: sorted(qualifying.selection)}}
        base = base.model_copy(update={"relative_game_count": None, "relative_game_position": None})
    if memory and memory.get("kind") == "cohort":
        group = Filter.model_validate(memory["filter"]) if memory.get("filter") else None
        if axes or (group and group.team):
            return _limit("Which player's appearances should I use for that rate?")
        populations = cohort_groups(tools, base, memory, group)
    else:
        populations = _selected(_populations(base, spec), memory or {})
    if not populations:
        return _limit("Which group of games should I use for that rate?")
    claim = await rates(tools, calc, populations, base.player_ids)
    anchor = _anchor(tools, base, spec, derived=calc.kind)
    if memory:
        anchor["game_selection"] = memory
    return Answer(claim, anchor)
