"""Compose box-score measures over release-scoped populations for public chat."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any

from app.conversation.game_selection import select_games, window_followup
from app.conversation.measure_calculation import Population, calculate
from app.conversation.measure_rankings import qualifying_population, rank
from app.conversation.measure_request import (
    COUNTS,
    SHOTS,
    Axis,
    Measure,
    MeasureSet,
    measures_in,
    mode_for,
    referenced_shot_measures,
    refers,
    shot_details,
    supported,
    switch_mode,
)
from app.conversation.publication import PublishedClaim, record_margin
from app.services.analyst_citations import requested_sources
from app.services.analyst_dispatch import season_matches
from app.services.analyst_tools import AnalystTools
from app.services.evidence_contracts import VerifiedClaim
from app.services.query_operations import (
    RANKING_OPERATIONS,
    names_three_point_attempt_share,
    normalize_text,
    without_outcome_rates,
)
from app.services.query_resolution import ResolvedQuery, resolve_query
from app.services.season_scope import (
    explicit_phase,
    phase_only,
    resets_season,
    separate_phases,
)

_GROUP_REFERENCE = re.compile(r"\b(?:those|these|same|both|them|their|each)\b")
_GAME_REFERENCE = re.compile(r"\b(?:those|these|same|qualifying) games\b|\bagainst them\b")
_FULL = re.compile(r"\b(?:full|whole|entire|overall) (?:regular )?season\b")
_COMPARING = re.compile(r"\b(?:compar\w+|chang\w+|better|different|more|higher)\b")
_LEADER = re.compile(r"\b(?:leader|led|lead|most)\b")
_TEAM = re.compile(r"\b(?:team|knicks|we|our|nyk)\b")
_SINGULAR = re.compile(r"\b(?:he|him|his|that player)\b")
_EXPLICIT_OPERATIONS = frozenset({"player_game_summary", "player_threshold", "period_scoring"})
_ROAD = re.compile(r"\b(?:away|road)\b")
_WIN = re.compile(r"\b(?:wins?|won)\b")
_LOSS = re.compile(r"\b(?:loss(?:es)?|lost)\b")


@dataclass(frozen=True)
class Answer:
    claim: PublishedClaim
    anchor: dict[str, Any]
    leader: str | None = None


def _anchor(
    tools: AnalystTools, base: ResolvedQuery, spec: MeasureSet, **extras: Any
) -> dict[str, Any]:
    return {
        "release": tools.release.version,
        "scope_origin": tools.state["scope_origin"],
        "scope": base.model_dump(mode="json", exclude_defaults=True),
        "measure_set": spec.model_dump(mode="json", exclude_defaults=True),
        **extras,
    }


def _answer(
    claims: list[VerifiedClaim], anchor: dict[str, Any], *, leader: str | None = None
) -> Answer:
    first = claims[0]
    return Answer(
        PublishedClaim(
            authority=first.claim_id,
            text=" ".join(claim.statement for claim in claims),
            record_margin=record_margin(claims),
            subject=first.subject_id if len({claim.subject_id for claim in claims}) == 1 else None,
            game_ids=frozenset(gid for claim in claims for gid in claim.game_ids or ()),
        ),
        anchor,
        leader,
    )


_AXIS_FIELDS: dict[Axis, str] = {
    "phase": "season_type",
    "venue": "home_away",
    "outcome": "game_result",
    "opponent": "opponent_id",
}


def _axes(
    q: str, scope: ResolvedQuery, measures: tuple[Measure, ...], prior: MeasureSet
) -> tuple[Axis, ...]:
    result: list[Axis] = []
    home, road = bool(re.search(r"\bhome\b", q)), bool(_ROAD.search(q))
    outcome = without_outcome_rates(q)
    wins, losses = bool(_WIN.search(outcome)), bool(_LOSS.search(outcome))
    if separate_phases(q):
        result.append("phase")
    if home and road:
        result.append("venue")
    if wins and losses and any(m.key != "record" for m in measures):
        result.append("outcome")
    if scope.comparison and all(group.kind == "opponent" for group in scope.comparison.groups):
        result.append("opponent")
    if not prior.axes or _FULL.search(q) or resets_season(q):
        return tuple(result)
    if scope.relative_game_count:
        return tuple(result)
    replaces: dict[Axis, bool] = {
        "phase": bool(explicit_phase(q)),
        "venue": (home or road) and not _COMPARING.search(q),
        "outcome": wins or losses,
        "opponent": bool(scope.team_ids),
    }
    return tuple(dict.fromkeys([*result, *(axis for axis in prior.axes if not replaces[axis])]))


def _previous_set(scope: ResolvedQuery, saved: dict[str, Any]) -> MeasureSet:
    if data := saved.get("measure_set"):
        return MeasureSet.model_validate(data)
    comparison = scope.comparison
    axis: Axis | None = None
    opponents: tuple[str, ...] = ()
    if comparison:
        match comparison.groups[0].kind:
            case "season_phase":
                axis = "phase"
            case "home_away":
                axis = "venue"
            case "opponent":
                axis = "opponent"
                opponents = tuple(g.opponent_id for g in comparison.groups if g.opponent_id)
    key = scope.metric or (comparison.metric if comparison else None)
    if scope.operation == "team_record":
        key = "record"
    if not key and comparison:
        key = {"record": "record", "points_per_game": "points", "points": "points"}.get(
            comparison.team_metric or ""
        )
    mode = scope.aggregation or (comparison.aggregation if comparison else None) or "total"
    if comparison and comparison.team_metric == "points_per_game":
        mode = "average"
    measures = (Measure(key=key, mode=mode),) if key in COUNTS else ()
    return MeasureSet(measures=measures, axes=(axis,) if axis else (), opponents=opponents)


def _base(scope: ResolvedQuery) -> ResolvedQuery:
    filters = scope.comparison.filters if scope.comparison else None
    return scope.model_copy(
        update={
            "comparison": None,
            "operation": "player_metric" if scope.player_ids else None,
            "opponent_id": filters.opponent_id if filters else scope.opponent_id,
            "game_result": filters.game_result if filters else scope.game_result,
            "home_away": filters.home_away if filters else scope.home_away,
            "date_start": filters.date_start if filters else scope.date_start,
            "date_end": filters.date_end if filters else scope.date_end,
            "metric": None,
            "stat": None,
            "aggregation": None,
            "requested_measures": (),
            "requires_clarification": False,
            "clarification_reason": None,
            "clarification_question": None,
            "clarification_options": [],
        }
    )


def _populations(base: ResolvedQuery, spec: MeasureSet) -> list[Population]:
    values: dict[Axis, tuple[str, ...]] = {
        "phase": ("regular", "playoffs"),
        "venue": ("home", "away"),
        "outcome": ("W", "L"),
        "opponent": spec.opponents,
    }
    scopes = [base]
    for axis in spec.axes:
        scopes = [
            scope.model_copy(update={_AXIS_FIELDS[axis]: value})
            for scope in scopes
            for value in values[axis]
        ]
    return [Population("", scope) for scope in scopes]


def _current_scope(
    q: str, scope: ResolvedQuery, prior: ResolvedQuery | None, axes: tuple[Axis, ...]
) -> ResolvedQuery:
    base = _base(scope)
    phase = explicit_phase(q)
    full = bool(_FULL.search(q) or resets_season(q))
    interval = base.date_start or base.date_end or base.relative_game_count
    if prior:
        before = _base(prior)
        changes_subject = bool(base.player_ids and base.player_ids != prior.player_ids)
        subject = re.sub(r"\b(?:games (?:that )?(?:the )?)?(?:knicks|nyk|we) (?:won|lost)\b", "", q)
        explicit_team = bool(_TEAM.search(subject) and not base.player_ids)
        if not base.player_ids and not explicit_team:
            base = base.model_copy(update={"player_ids": before.player_ids})
        if not full:
            if not phase and not interval and (axes or not base.game_ids):
                base = base.model_copy(update={"season_type": before.season_type})
            elif not phase and _GAME_REFERENCE.search(q):
                base = base.model_copy(update={"season_type": before.season_type})
            if not changes_subject or _GAME_REFERENCE.search(q):
                for key in ("opponent_id", "home_away", "game_result"):
                    if not getattr(base, key) and getattr(before, key):
                        base = base.model_copy(update={key: getattr(before, key)})
            if not (phase or interval or explicit_team or changes_subject) and not base.game_ids:
                base = base.model_copy(
                    update={
                        key: getattr(before, key)
                        for key in (
                            "game_ids",
                            "date_start",
                            "date_end",
                            "relative_game_count",
                            "relative_game_position",
                            "team_game_window",
                        )
                    }
                )
    if full:
        base = base.model_copy(
            update={
                "game_ids": [],
                "date_start": None,
                "date_end": None,
                "relative_game_count": None,
                "relative_game_position": None,
                "opponent_id": scope.opponent_id if scope.team_ids else None,
                "home_away": None,
                "game_result": None,
            }
        )
    # Resolver game IDs enumerate its explicit filters as well as pinned dates. A split owns
    # its axis, so never seed both lanes with IDs already restricted to one side.
    if axes:
        updates = {_AXIS_FIELDS[axis]: "combined" if axis == "phase" else None for axis in axes}
        base = base.model_copy(update={**updates, "game_ids": []})
    elif prior and phase and phase != prior.season_type and not interval:
        base = base.model_copy(update={"game_ids": []})
    elif (
        prior
        and _GAME_REFERENCE.search(q)
        and base.opponent_id == prior.opponent_id
        and not (phase or interval)
    ):
        base = base.model_copy(update={"game_ids": prior.game_ids})
    return base.model_copy(update={"operation": "player_metric" if base.player_ids else None})


async def measure_answer(tools: AnalystTools, saved: dict[str, Any]) -> Answer | None:
    scope = tools.scope
    assert scope is not None
    q = normalize_text(tools.question)
    if (
        not season_matches(tools)
        or scope.periods
        or requested_sources(tools.question)
        or not supported(q)
        or names_three_point_attempt_share(q)
        or scope.clarification_reason == "ambiguous_interval"
    ):
        return None
    if scope.comparison and (
        scope.comparison.filters.window
        or any(
            g.kind not in {"season_phase", "home_away", "opponent"} for g in scope.comparison.groups
        )
    ):
        return None
    previous = None
    if saved.get("release") == tools.release.version and saved.get("scope", {}).get("intent"):
        previous = ResolvedQuery.model_validate(saved["scope"])
    old = _previous_set(previous, saved) if previous else MeasureSet(measures=())
    named = measures_in(tools.question)
    reference = (
        refers(q) or phase_only(q) or bool(old.axes and re.search(r"\b(?:too|as well)\b", q))
    )
    prior = previous if reference else None
    if prior and _SINGULAR.search(q) and not scope.player_ids and len(prior.player_ids) > 1:
        return None
    if (
        prior
        and scope.player_ids
        and prior.player_ids
        and scope.player_ids != prior.player_ids
        and not _GAME_REFERENCE.search(q)
    ):
        prior = None
        if tools.state["scope_origin"] == "verified_followup":
            scope = await resolve_query(
                tools.db, tools.question, intent=scope.intent, data_version=tools.release.version
            )
        if scope.requires_clarification and scope.clarification_reason != "ambiguous_metric":
            return None
    if previous and not prior and (saved.get("game_selection") or old.axes):
        if re.search(r"\b(?:that|they|by round|the venue)\b", q) and not scope.player_ids:
            prior = previous
    if scope.clarification_reason == "ambiguous_player":
        if not (scope.comparison and _TEAM.search(q) and not scope.player_ids):
            return None
        scope = scope.model_copy(
            update={"requires_clarification": False, "clarification_reason": None}
        )
    if scope.comparison and scope.comparison.team_metric == "points_per_game":
        named = switch_mode(named, "average")
    if prior and prior.relative_game_count:
        scope, named = window_followup(q, scope, prior, named, old)
    if not scope.comparison and (
        selected := await select_games(
            tools,
            q,
            _current_scope(q, scope, prior, ()),
            prior,
            named,
            old,
            saved.get("game_selection", {}) if prior else {},
        )
    ):
        return _answer(
            selected.claims,
            _anchor(tools, selected.scope, selected.spec, game_selection=selected.memory),
        )
    if (
        scope.operation == "player_game_summary"
        and prior
        and old.measures
        and not named
        and mode_for(q)
        and _GROUP_REFERENCE.search(q)
    ):
        scope = _base(prior)
    if (
        scope.operation_reason
        or scope.clarification_reason not in {None, "ambiguous_metric"}
        or scope.operation in RANKING_OPERATIONS | _EXPLICIT_OPERATIONS
    ):
        return None
    if prior:
        extra = referenced_shot_measures(tools.question, old.measures)
        if extra:
            named = tuple(dict.fromkeys((*named, *extra)))
        if "both months" in q and extra:
            named = tuple(dict.fromkeys((*old.measures, *named)))
    old_leader = saved.get("measure_leader", {}) if previous else {}
    ranking_ask = (
        scope.operation == "player_leaderboard"
        or _LEADER.search(q)
        and (
            not scope.player_ids
            and mode_for(q)
            or old_leader
            and re.search(r"\b(?:who|leader)\b", q)
        )
    )
    if ranking_ask:
        leader_prior = (
            previous
            if old_leader and (reference or re.search(r"\bcompare (?:with|to) who\b", q))
            else None
        )
        result = rank(
            tools,
            _current_scope(q, scope, leader_prior, ()),
            leader_prior,
            old_leader if leader_prior else {},
            named,
        )
        if result:
            anchor = _anchor(
                tools, result.scope, MeasureSet(measures=()), measure_leader=result.memory
            )
            return _answer(result.claims, anchor, leader=result.leader)
        return None
    if (
        prior
        and not named
        and old.measures
        and (
            explicit_phase(q)
            or phase_only(q)
            or _GROUP_REFERENCE.search(q)
            and mode_for(q)
            or shot_details(q)
            or _FULL.search(q)
            or _WIN.search(q)
            and _LOSS.search(q)
        )
    ):
        named = switch_mode(old.measures, mode_for(q))
    elif (
        prior
        and old.measures
        and any(m.key == "games" for m in named)
        and all(m.key == "games" for m in named)
        and _GROUP_REFERENCE.search(q)
        and mode_for(q)
    ):
        named = (*switch_mode(old.measures, mode_for(q)), *named)
    if not named:
        return None
    axes = _axes(q, scope, named, old if prior else MeasureSet(measures=()))
    full = bool(_FULL.search(q) or resets_season(q))
    if (
        _GROUP_REFERENCE.search(q)
        and not prior
        and not (scope.player_ids or _TEAM.search(q) or axes)
    ):
        return None
    if (
        prior
        and not mode_for(q)
        and old.measures
        and (old.axes or any(m.key in {"offensive_rebounds", "defensive_rebounds"} for m in named))
        and any(m.mode == "average" for m in old.measures)
    ):
        named = switch_mode(named, "average")
    shot = any(m.key in SHOTS for m in named)
    special = any(
        m.key in {"offensive_rebounds", "defensive_rebounds", "games"} or m.mode == "percentage"
        for m in named
    )
    special |= bool(scope.relative_game_count and not scope.player_ids and mode_for(q))
    carry = bool(prior and (saved.get("measure_set") or _GAME_REFERENCE.search(q) or old.axes))
    if not (len(named) > 1 or shot or special or carry or "outcome" in axes or "venue" in axes):
        return None
    if len(named) > 8 or len(scope.team_ids) > 1 and "opponent" not in axes:
        return None
    base = _current_scope(q, scope, prior, axes)
    cutoff = (
        prior
        if prior
        and prior.operation == "player_threshold"
        and _GAME_REFERENCE.search(q)
        and not (full or explicit_phase(q) or scope.date_start or scope.date_end)
        else None
    )
    if cutoff and any(m.key == "record" for m in named):
        base = base.model_copy(update={"player_ids": []})
    if scope.requires_clarification and not (
        base.player_ids
        or _TEAM.search(q)
        or prior
        and (axes or prior.relative_game_count)
        or shot
        and _ROAD.search(q)
    ):
        return None
    team_only = {"record", "margin", "points_allowed", "win_percentage", "loss_percentage"}
    if base.player_ids and any(m.key in team_only for m in named):
        return None
    if not (base.player_ids or prior or _TEAM.search(q) or any(m.key in team_only for m in named)):
        return None
    if not base.player_ids and any(m.key in {"minutes", "plus_minus"} for m in named):
        return None
    if axes and base.relative_game_count:
        return None
    opponents: tuple[str, ...] = ()
    if "opponent" in axes:
        opponents = old.opponents
        if scope.comparison:
            opponents = (
                tuple(g.opponent_id for g in scope.comparison.groups if g.opponent_id) or opponents
            )
    spec = MeasureSet(measures=named, axes=axes, opponents=opponents)
    populations = _populations(base, spec)
    if (
        prior
        and prior.relative_game_count
        and base.relative_game_count
        and _GROUP_REFERENCE.search(q)
        and (prior.relative_game_position != base.relative_game_position)
    ):
        populations = [Population("", _base(prior)), *populations]
    if cutoff:
        if not (selected := qualifying_population(tools, cutoff, base)):
            return None
        populations = [
            replace(
                selected,
                scope=pop.scope.model_copy(
                    update={
                        "relative_game_count": None,
                        "relative_game_position": None,
                        "game_ids": [],
                    }
                ),
            )
            for pop in populations
        ]
        claims = await calculate(tools, spec, populations, base.player_ids)
        return _answer(claims, _anchor(tools, cutoff, spec))
    if (
        prior
        and not axes
        and _COMPARING.search(q)
        and (full or explicit_phase(q) or "both months" in q)
        and prior.player_ids == base.player_ids
    ):
        before = _base(prior)
        if (before.season_type, before.opponent_id, before.date_start, before.date_end) != (
            base.season_type,
            base.opponent_id,
            base.date_start,
            base.date_end,
        ):
            populations = [*_populations(before, old), *populations]
    claims = await calculate(tools, spec, populations, base.player_ids)
    return _answer(claims, _anchor(tools, base, spec))
