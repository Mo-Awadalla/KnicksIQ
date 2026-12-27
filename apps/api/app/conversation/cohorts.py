"""A player's game-level condition is not necessarily the statistic being asked for."""

from __future__ import annotations

import re
from typing import Any, Literal

from app.conversation.cohort_windows import relative_groups, relative_request
from app.conversation.game_selection import Constraint, conditions
from app.conversation.measure_calculation import Population, calculate
from app.conversation.measure_rankings import qualifying_population
from app.conversation.measure_request import (
    Measure,
    MeasureSet,
    measures_in,
    mode_for,
    previous_set,
    refers,
    supported,
    switch_mode,
)
from app.conversation.measure_sets import _anchor, _base
from app.conversation.publication import PublishedClaim
from app.conversation.result_values import Answer, grouped_result, window_difference
from app.services.analyst_citations import requested_sources
from app.services.analyst_dispatch import season_matches
from app.services.analyst_player_stats import complete_appearances
from app.services.analyst_tools import AnalystTools
from app.services.player_identity import player_aliases
from app.services.query_operation_decisions import (
    UNSUPPORTED_CUTOFF,
    UNSUPPORTED_MARGIN_WITHOUT_COUNT,
)
from app.services.query_operations import is_record_request, threshold_text, without_outcome_rates
from app.services.query_resolution import ResolvedQuery
from app.services.season_scope import explicit_phase, separate_phases
from pydantic import BaseModel

_START = re.compile(
    r"\b(?:as (?:a )?starter|in (?:his |the )?starts|starts|started|starting five)\b"
)
_BENCH = re.compile(r"\b(?:off (?:the )?bench|as (?:a )?reserve|bench appearances?)\b")
_ROLE_SPLIT = re.compile(r"\b(?:each role|both roles)\b")
_PRESENCE = re.compile(
    r"\b(?:(?<!compared )with(?! (?:the )?(?:this|last|previous|prior|20\d\d)\b)|"
    r"without|missed|sits?|sat|played|plays|didn t play|did not play)\b"
)
_MISSED = re.compile(
    r"\b(?:without player|player (?:sat out|sits out|was out|is out|did not play|"
    r"didn t play|doesn t play))\b"
    r"|\bplayer (?:missed|misses)(?=$| (?:games?|this|last|in|at|against|on|during|for|"
    r"vs|versus|compared|and)\b)"
)
_PLAYED = re.compile(r"\b(?:with player|player (?:plays|played|playing|in the lineup))\b")
_BOTH = re.compile(r"\b(?:with and without|with (?:vs|versus) without|with player and without)\b")
_ROTATION = re.compile(
    r"\b(?:on|off) (?:the )?(?:court|floor)\b|\bon off\b|\bon (?:the )?bench\b"
    r"|\bpossessions? (?:with|without)\b"
)
_CONDITION = re.compile(r"\b(?:when|whenever|where|if|in games|in which)\b")
_TEAM = re.compile(r"\b(?:knicks|new york|nyk|team|we|our)\b")
_TEAM_ACTOR = re.compile(r"\b(?:knicks|team|we) (?:scores?|scored|averag\w*|have|had)\b")
_RANGE = re.compile(r"\bbetween \d+ and \d+ (?:points?|assists?|rebounds?|minutes?|threes)\b")
_RESULTS = re.compile(r"\b(?:wins?|won|loss(?:es)?|lose|lost)\b")
_REFERENCE = re.compile(r"\b(?:those|these|them|same|qualifying)\b")
_FOLLOW = re.compile(r"^(?:and|what about|how about|now|only|just)\b")
_STAT = re.compile(
    r"\b(?:how many|how often|wins?|losses|record|averag\w*|totals?|per game|[par]pg|percent\w*)\b"
)
_DISCUSSION = re.compile(
    r"\b(?:why|should|would|what if|think|take on|opinion|explain|better off)\b"
)
_TEAM_ONLY = {"record", "win_percentage", "loss_percentage", "points_allowed", "margin"}
_RECORD = Measure(key="record", mode="total")
Role = Literal["starter", "bench", "played", "missed"]


class Filter(BaseModel, frozen=True):
    roles: tuple[Role, ...]
    limits: tuple[Constraint, ...] = ()
    team: bool


def cohort_request(question: str, saved: dict[str, Any]) -> bool:
    return _wants_cohort(threshold_text(question), saved)


def _wants_cohort(q: str, saved: dict[str, Any]) -> bool:
    memory = saved.get("game_selection", {})
    if memory.get("filter") and re.match(r"what if (?:he|they)\b", q):
        return bool(conditions(q) and re.search(r"\d", q))
    if _DISCUSSION.search(q):
        return False
    if relative_request(q, saved):
        return True
    scope = saved.get("scope", {})
    if memory.get("kind") == "cohort" and (_REFERENCE.search(q) or _FOLLOW.search(q)):
        if _PRESENCE.search(q) or re.search(r"\b(?:home|road|away|against)\b", q):
            return True
        return bool(_STAT.search(q) or measures_in(q) or _START.search(q) or _BENCH.search(q))
    if scope.get("operation") == "player_threshold" and _REFERENCE.search(q) and _RESULTS.search(q):
        return True
    if _START.search(q) or _BENCH.search(q) or _ROLE_SPLIT.search(q):
        return bool(
            _STAT.search(q) or measures_in(q) or (scope.get("player_ids") and _FOLLOW.search(q))
        )
    if not _STAT.search(q):
        return False
    if re.search(r"\b(?:how many|how often|count)\b", q):
        parsed = conditions(q)
        if _RANGE.search(q) or parsed and parsed[1]:
            return True
    return bool(
        _CONDITION.search(q)
        or _ROTATION.search(q)
        or _PRESENCE.search(q)
        and (_TEAM.search(q) or _outcome(q))
    )


def _limit(tools: AnalystTools, text: str) -> Answer:
    return Answer(PublishedClaim(f"{tools.release.version}:cohort:unavailable", text), {})


def _roles(q: str, name: str) -> tuple[Role, ...]:
    if _ROLE_SPLIT.search(q):
        return ("starter", "bench")
    roles: list[Role] = []
    if _START.search(q):
        roles.append("starter")
    if _BENCH.search(q):
        roles.append("bench")
    if roles:
        return tuple(roles)
    aliases = "|".join(re.escape(word) for word in player_aliases(name))
    subject = re.sub(rf"\b(?:{aliases}|he|him)\b", "player", q)
    if _BOTH.search(subject) or _MISSED.search(subject) and _PLAYED.search(subject):
        return ("played", "missed")
    if _MISSED.search(subject):
        return ("missed",)
    if _PLAYED.search(subject):
        return ("played",)
    return ()


def _label(role: Role, name: str, group: Filter) -> str:
    label = {
        "starter": f"when {name} started" if group.team else "as a starter",
        "bench": f"when {name} came off the bench" if group.team else "off the bench",
        "played": f"with {name}",
        "missed": f"without {name}",
    }[role]
    if group.limits:
        predicate = " and ".join(c.describe() for c in group.limits)
        label = (
            f"when {name} recorded {predicate}" if role == "played" else f"{label} with {predicate}"
        )
    return label


def _populations(
    tools: AnalystTools,
    name: str,
    group: Filter,
    window: Population,
) -> list[Population]:
    """Only a reconciled box or an explicit zero proves a nonappearance."""
    base = window.scope
    pid = base.player_ids[0]
    games = {
        g.id: g
        for g in tools.selected_games(base)
        if g.status == "final"
        and g.away_score != g.home_score
        and (window.selection is None or g.id in window.selection)
    }
    rows = {s.game_id: (s, p) for s, p in tools.rows if s.player_id == pid and s.game_id in games}
    omitted = [
        gid
        for gid, game in games.items()
        if not base.player_window and gid not in rows and complete_appearances(tools, game)
    ]
    if not rows and not omitted:
        return []
    if base.player_window:
        appearances = [gid for gid in games if gid in rows and rows[gid][0].minutes > 0]
        n = base.relative_game_count or 0
        ids = appearances[:n] if base.relative_game_position == "first" else appearances[-n:]
        rows = {gid: rows[gid] for gid in ids}
    known = len(rows) + len(omitted)
    missing = len(games) - known if not base.player_window else 0
    evidence = [tools.receipt(games[gid], s, p) for gid, (s, p) in rows.items()]
    evidence.extend(tools.receipt(games[gid]) for gid in omitted)
    target = base.model_copy(update={"player_ids": [], "operation": None}) if group.team else base
    if group.team and base.player_window:
        # The selected player appearances already fix the dates. A second team
        # window would drop games when he missed a more recent team game.
        target = target.model_copy(
            update={"relative_game_count": None, "relative_game_position": None}
        )
    results = []
    for role in group.roles:
        selected = list(omitted) if role == "missed" else []
        for gid, (row, _) in rows.items():
            if role == "missed":
                if row.minutes == 0:
                    selected.append(gid)
                continue
            if row.minutes <= 0 or (role != "played" and row.starter != (role == "starter")):
                continue
            if all(limit.matches(row) for limit in group.limits):
                selected.append(gid)
        label = _label(role, name, group)
        if window.label:
            label += f" in the {window.label}"
        if group.team and base.player_window:
            label += f" in his {base.relative_game_position} {base.relative_game_count} appearances"
        if missing:
            label += " (missing player box scores excluded)"
        condition = tools.claim(
            subject=f"player:{pid}",
            metric="qualifying_games",
            value=len(selected),
            unit="games",
            games=[games[gid] for gid in selected],
            evidence=evidence,
            statement=f"{len(selected)} games {label}.",
            scope=base,
            sample=len(selected),
            denominator=known,
            considered_game_ids=list(games),
            eligibility={"role": role, "conditions": [c.model_dump() for c in group.limits]},
        )
        results.append(Population(label, target, frozenset(selected), condition.claim_id))
    return results


def _outcome(q: str) -> bool:
    return bool(
        is_record_request(q)
        or _RESULTS.search(without_outcome_rates(q))
        and re.search(
            r"\b(?:how many (?:of|games?|wins?|losses|did)|how often|wins? did|losses did)\b", q
        )
        and not re.search(r"\b(?:in|during) (?:the |their )?(?:wins?|losses)\b", q)
    )


async def _window_answer(
    tools: AnalystTools, q: str, base: ResolvedQuery, window: dict[str, Any], old: MeasureSet
) -> Answer:
    named = (_RECORD,) if _outcome(q) else measures_in(tools.question) or old.measures
    if not named:
        return _limit(tools, "Which stat should I use for those games?")
    team = not base.player_ids or any(m.key in _TEAM_ONLY for m in named)
    if team and any(m.key in {"minutes", "plus_minus"} for m in named):
        return _limit(tools, "Which player's numbers should I check for those games?")
    target = base.model_copy(update={"player_ids": [], "operation": None}) if team else base
    spec = MeasureSet(measures=named)
    groups = [Population(label, target, frozenset(ids)) for label, ids in window["groups"].items()]
    claims = await calculate(tools, spec, groups, target.player_ids)
    return grouped_result(
        claims,
        _anchor(tools, base, spec, game_selection=window),
        lead=window_difference(spec, claims) if len(groups) == 2 else "",
    )


def cohort_groups(
    tools: AnalystTools, base: ResolvedQuery, window: dict[str, Any], group: Filter | None
) -> list[Population]:
    spans = [
        Population(label, base, frozenset(ids)) for label, ids in window.get("groups", {}).items()
    ] or [Population("", base)]
    if not group:
        return spans
    if len(base.player_ids) != 1:
        return []
    name = next((p.full_name for _, p in tools.rows if p.id == base.player_ids[0]), None)
    if not name:
        return []
    groups = []
    for span in spans:
        if not (matching := _populations(tools, name, group, span)):
            return []
        groups.extend(matching)
    return groups


async def cohort_answer(tools: AnalystTools, saved: dict[str, Any]) -> Answer | None:
    scope = tools.scope
    assert scope is not None
    q = threshold_text(tools.question)
    if not _wants_cohort(q, saved) or not season_matches(tools):
        return None
    if scope.operation_reason not in {None, UNSUPPORTED_CUTOFF, UNSUPPORTED_MARGIN_WITHOUT_COUNT}:
        return None
    previous = saved.get("scope", {})
    prior = None
    if saved.get("release") == tools.release.version and previous.get("intent"):
        prior = ResolvedQuery.model_validate(previous)
    memory = saved.get("game_selection", {}) if prior else {}
    old = previous_set(prior, saved) if prior else MeasureSet(measures=())
    follow = bool(
        prior and refers(q) and not (scope.player_ids and scope.player_ids != prior.player_ids)
    )
    if scope.clarification_reason not in {None, "ambiguous_metric", "missing_reference"}:
        return None
    if _ROTATION.search(q):
        if scope.player_ids:
            return _limit(
                tools,
                "I can check games he played or missed, but I can't separate possessions "
                "on and off the court.",
            )
        return None
    if requested_sources(tools.question):
        return None
    base = _base(scope)
    window = {}
    if relative_request(q, saved):
        selected = relative_groups(tools, q, base, prior, memory)
        if not selected:
            return _limit(tools, "Which games or appearances should the earlier stretch precede?")
        base, window = selected
    elif prior and follow and memory.get("kind") == "cohort" and memory.get("groups"):
        base, window = prior, memory
    if window and not (
        _START.search(q) or _BENCH.search(q) or _CONDITION.search(q) or memory.get("filter")
    ):
        if scope.periods or not supported(q) or scope.threshold:
            return _limit(tools, "Which box-score stat should I compare across those games?")
        return await _window_answer(tools, q, base, window, old)
    if prior and prior.operation == "player_threshold" and _REFERENCE.search(q) and _outcome(q):
        target = _base(prior).model_copy(
            update={"player_ids": [], "operation": None, "relative_game_count": None}
        )
        if not (population := qualifying_population(tools, prior, target)):
            return _limit(tools, "I can't verify which games met that cutoff.")
        spec = MeasureSet(measures=(_RECORD,))
        return grouped_result(
            await calculate(tools, spec, [population], []), _anchor(tools, prior, spec)
        )
    inherited = memory.get("filter") if follow and memory.get("kind") == "cohort" else None
    if not base.player_ids and follow and prior:
        base = base.model_copy(update={"player_ids": prior.player_ids})
    if len(base.player_ids) != 1:
        if "without" in q or (
            base.player_ids and (_CONDITION.search(q) or _PRESENCE.search(q)) and _outcome(q)
        ):
            return _limit(tools, "Which one player's games should I use for that split?")
        return None
    name = next((p.full_name for _, p in tools.rows if p.id == base.player_ids[0]), None)
    if not name:
        return _limit(tools, "I can't verify that player's box scores for this season.")
    roles = _roles(q, name)
    result = _outcome(q)
    if _RANGE.search(q):
        return _limit(tools, "Should I include both endpoints of that range?")
    if roles == ("played",) and scope.team_game_window and not result and not _TEAM_ACTOR.search(q):
        # Here the team supplies the dates, not the scoring subject.
        return None
    conditional = bool(_CONDITION.search(q) and (result or _TEAM.search(q)))
    if not (roles or conditional or inherited):
        return None
    parsed = conditions(q)
    if (
        not parsed
        or scope.periods
        or scope.comparison
        or len(scope.team_ids) > 1
        or separate_phases(q)
    ):
        return _limit(tools, "Which single game-level condition should I use?")
    rest, limits = parsed
    if not limits and scope.threshold and scope.threshold.subject == "own_points":
        limits = (
            Constraint(metric=scope.metric or "points", cutoff=scope.threshold, percent=False),
        )
    prior_filter = Filter.model_validate(inherited) if inherited else None
    if prior_filter:
        roles = roles or prior_filter.roles
        limits = limits or prior_filter.limits
    if not roles and not limits:
        if result or _TEAM_ACTOR.search(q):
            return _limit(tools, "Which player stat and cutoff should I use to select the games?")
        return None
    # In a saved split, changing a numeric cutoff is a request to recalculate it.
    wording = q.removeprefix("what if ") if prior_filter and limits else q
    if not supported(_START.sub("", _BENCH.sub("", wording))) or ("missed" in roles and limits):
        return _limit(tools, "I can't verify that condition from game box scores.")
    named = measures_in(rest)
    if result:
        named = tuple(dict.fromkeys((_RECORD, *named)))
        if base.game_result:
            base = base.model_copy(update={"game_result": None, "game_ids": []})
    elif not named and follow:
        named = switch_mode(old.measures, mode_for(q))
    if not named and re.search(r"\b(?:how many|how often)\b", rest):
        named = (Measure(key="games", mode="total"),)
    if not named:
        return _limit(tools, "Which box-score stat should I check for those games?")
    team = bool(
        any(m.key in _TEAM_ONLY for m in named)
        or "missed" in roles
        or _TEAM.search(rest)
        and (conditional or "played" in roles)
        or _TEAM_ACTOR.search(rest)
        or prior_filter
        and prior_filter.team
        and not re.search(r"\b(?:he|his|him)\b", rest)
    )
    if team and any(m.key in {"minutes", "plus_minus"} for m in named):
        return _limit(tools, "Do you mean the player's numbers or the team's results?")
    if follow and prior and not explicit_phase(q) and not scope.date_start and not scope.date_end:
        base = base.model_copy(update={"season_type": prior.season_type})
    if team and base.relative_game_count and not re.search(r"\b(?:his|appearances?)\b", q):
        base = base.model_copy(update={"team_game_window": True})
    group = Filter(roles=roles or ("played",), limits=limits, team=team)
    if not (groups := cohort_groups(tools, base, window, group)):
        return _limit(
            tools, f"I can't verify {name}'s participation from the box scores for those games."
        )
    spec = MeasureSet(measures=named)
    claims = await calculate(tools, spec, groups, [] if team else base.player_ids)
    selection = {**window, "kind": "cohort", "filter": group.model_dump(mode="json")}
    return grouped_result(claims, _anchor(tools, base, spec, game_selection=selection))
