"""Turn verified claims into the next question's subject, measure and populations."""

from __future__ import annotations

import re
from typing import Any

from app.conversation.metric_context import metric_question, short_average
from app.conversation.publication import PublishedClaim
from app.services.analyst_citations import requested_sources
from app.services.analyst_dispatch import season_matches
from app.services.analyst_exploration import (
    available_metrics,
    compare_cohorts,
    comparison_split,
)
from app.services.analyst_hidden_change import hidden_shift
from app.services.analyst_intent import asks_three_volume, entry_mode
from app.services.analyst_player_stats import METRICS, observed_appearances
from app.services.analyst_radar import radar_discovery
from app.services.analyst_stat_metrics import METRICS as COHORT_METRICS
from app.services.analyst_stat_metrics import RADAR_METRICS
from app.services.analyst_tools import AnalystTools
from app.services.evidence_contracts import CohortCall, ToolResult
from app.services.query_operations import (
    RANKING_OPERATIONS,
    REFERENTIAL_ASK,
    names_three_point_attempt_share,
    needs_game_scope,
    normalize_text,
    requested_aggregation,
)
from app.services.query_resolution import ResolvedQuery
from app.services.season_scope import phase_only

_FACT_ASK = re.compile(
    r"\b(?:how many|how much|score[ds]?|scoring|final|points?|pts|rebounds?|boards|assists?|"
    r"steals?|blocks?|turnovers?|minutes|threes|three[- ]pointers?|shooting|shot|percent(?:age)?|"
    r"field goals?|free throws?|plus[- ]minus|record|averag\w*|stats?|stat ?line|box score|"
    r"what happened|who (?:led|won|scored)|beat|lost to|margin|won by|lost by|wins?|losses|"
    r"streak|[parm]pg|3pa|playing time|numbers behind|sample size|big enough sample|"
    r"compare\b.{0,60}\b(?:offense|defense|games)|scorers?|rebounding|best defensive game|"
    r"(?:the|that|this) \w+ game|droughts?|lead changes?|"
    r"how did .{1,36} (?:do|perform|fare|look)|"
    r"(?:play|fare|shoot) (?:well|better)|more productive|(?:vs|versus|against|aginst) [a-z]+)\b",
    re.I,
)
_DISCOVERY = re.compile(
    r"\b(?:(?:something|anything) (?:interesting|surprising|unusual|less obvious)|"
    r"(?:interesting|surprising|fun|unusual) (?:fact|stat)|different player)\b",
    re.I,
)
_MATCHUP = re.compile(r"\b(?:handle|attack|matchup|match up|fare against)\b.*\bdefen[cs]e\b", re.I)
_FOLLOW = re.compile(r"^(?:and\b|how about\b|what about\b|now\b)|\b(?:he|his|him)\b", re.I)
_SPLITS = {
    "all_star": ("pre_asb", "post_asb"),
    "home_away": ("away", "home"),
    "wins_losses": ("losses", "wins"),
}


_PLAIN_COMPARISON = re.compile(
    r"(?:(?:can|could|would) you )?(?:put |explain |say )?(?:that |this |it )?"
    r"(?:in )?(?:plain english|simpler terms|plain words)"
)


def explains_comparison(message: str, state: dict[str, Any], last_reply: str) -> bool:
    sample = state.get("sample", {})
    return bool(
        last_reply
        and sample.get("reply_id") == last_reply
        and sample.get("directions")
        and _PLAIN_COMPARISON.fullmatch(normalize_text(message))
    )


def wants_facts(message: str, state: dict[str, Any] | None = None) -> bool:
    if re.search(r"\b(?:your|a|an)\b.{0,30}\b(?:take|opinion)\b", message, re.I) and not re.search(
        r"\b(?:numbers|back it up|stats?|how many|using|cite|show me)\b", message, re.I
    ):
        return False
    q = normalize_text(message)
    reference = REFERENTIAL_ASK.search(q)
    return bool(
        _FACT_ASK.search(message)
        or needs_game_scope(q)
        or (reference and reference[0] not in {"tell me more", "why was that"})
        or names_three_point_attempt_share(q)
        or requested_sources(message)
        or _DISCOVERY.search(message)
        or _MATCHUP.search(message)
        or (state and state.get("sample") and metric_question(message))
        or (state and state.get("scope_origin") and (_FOLLOW.search(message) or phase_only(q)))
    )


def answer_refs(
    tools: AnalystTools,
    result: ToolResult,
    facts: dict[str, PublishedClaim],
    grouped: PublishedClaim | None,
) -> list[str]:
    scope = tools.scope
    assert scope is not None
    q = normalize_text(tools.question)
    if re.search(r"\?\s*\w|[.!]\s+[A-Za-z]", tools.question) or re.search(
        r"\b(?:think|take|opinion|quiz|why|argue|should|what if|would)\b", q
    ):
        return []
    if "explain" in q and scope.operation != "lowest_opponent_points_game":
        return []
    refs = list(facts)
    if result.candidates:
        candidate = result.candidates[0]
        if candidate.fact_family == "defensive_peers":
            return refs[:2]
        if candidate.fact_family in {"profile_drift", "single_game"}:
            return refs[:1]
        return []
    if result.scope.get("cohort") and result.status == "ok":
        return refs
    if result.scope.get("event_window"):
        return refs if len(refs) == 1 and len(result.evidence) == 2 else []
    if requested_sources(tools.question) or not result.claims:
        return []
    if grouped:
        return [ref for ref, fact in facts.items() if fact.authority == grouped.authority]
    ids = {c.claim_id for c in result.claims}
    refs = [ref for ref, fact in facts.items() if fact.authority in ids]
    if len(refs) != len(ids):
        return []
    if scope.comparison:
        return refs if result.status == "ok" else []
    if scope.operation == "player_metric":
        subjects = {c.subject_id for c in result.claims}
        return refs if all(f"player:{p}" in subjects for p in scope.player_ids) else []
    if scope.operation in RANKING_OPERATIONS or scope.operation in {
        "team_record",
        "period_scoring",
        "result_split",
        "player_game_summary",
    }:
        return refs if result.status == "ok" else []
    if len(refs) == 1 and (
        scope.metric
        or scope.stat
        or scope.aggregation
        or scope.operation == "player_leaderboard"
        or re.search(r"\b(?:final score|what was the score|who won|3pa|shots)\b", q)
    ):
        return refs
    return []


def discussion_anchor(
    tools: AnalystTools, result: ToolResult, claim: PublishedClaim
) -> dict[str, Any]:
    scope = tools.scope
    assert scope is not None
    state: dict[str, Any] = {
        "release": tools.release.version,
        "scope_origin": tools.state["scope_origin"],
    }
    data = scope.model_dump(mode="json", exclude_defaults=True)
    subject = claim.subject or ""
    if subject.startswith("player:") and len(scope.player_ids) < 2:
        data["player_ids"] = [int(subject.partition(":")[2])]
    verified = next((c for c in result.claims if c.claim_id == claim.authority), None)
    if verified:
        metric, _, aggregation = verified.metric_id.partition(":")
        if len(result.claims) == 1 and (small := short_average(verified)):
            state["short_average"] = small
        if metric in METRICS and aggregation in {"total", "average"}:
            data.update(metric=metric, aggregation=aggregation, operation="player_metric")
    if claim.single_game:
        data["game_ids"] = list(claim.game_ids)
    if cohort := result.scope.get("cohort"):
        state["comparison"] = cohort
    if verified and verified.metric_id.startswith("cohort:"):
        selected = next(
            (
                c
                for c in result.claims
                if c.metric_id == "cohort:3pa_rate"
                and c.subject_id == subject
                and c.game_ids == verified.game_ids
            ),
            verified,
        )
        if subject.startswith("player:") and isinstance(selected.value, dict):
            directions = {}
            pair = state.get("comparison", {})
            if pair.get("split") in {"first_last", "all_star"}:
                previous = tools.state.get("sample", {})
                if (
                    previous.get("subject") == subject
                    and tools.state.get("comparison") == pair
                    and tools.state.get("release") == tools.release.version
                ):
                    directions.update(previous.get("directions", {}))
                for item in result.claims:
                    key = item.metric_id.removeprefix("cohort:")
                    if (
                        item.subject_id == subject
                        and isinstance(item.value, dict)
                        and key
                        in {"3pa_rate", "3pa_per_game", "minutes_per_game", "points_per_game"}
                    ):
                        directions[key] = item.value["delta"]
            state["sample"] = {
                "directions": directions,
                "reply_id": tools.request_id,
                "subject": subject,
                "authority": selected.claim_id,
                "values": selected.value,
                "metric": selected.metric_id.partition(":")[2],
            }
    candidate = next((c for c in result.candidates if claim.authority in c.claim_ids), None)
    if candidate:
        seen = tools.state.get("delivered_fact_ids", [])
        state["delivered_fact_ids"] = [*seen[-9:], candidate.fact_id]
        state["last_subjects"] = [subject]
    state["scope"] = data
    return state


def sample_detail(tools: AnalystTools, state: dict[str, Any]) -> PublishedClaim | None:
    sample = state.get("sample")
    q = normalize_text(tools.question)
    plain = bool(sample and sample.get("directions") and _PLAIN_COMPARISON.fullmatch(q))
    if (
        not sample
        or state.get("release") != tools.release.version
        or not plain
        and not re.fullmatch(
            r"(?:(?:please |can you )?show me (?:the )?numbers behind that|"
            r"is that (?:a )?(?:big|large) enough (?:of a )?sample|what s the sample size)",
            q,
        )
    ):
        return None
    pid = int(sample["subject"].split(":")[1])
    name = next(p.full_name for _, p in tools.rows if p.id == pid)
    value = sample["values"]
    target = value["sample_size_games"]
    base = value.get("baseline_sample_size")
    if not base:
        units = value["denominator_name"].replace("_", " ")
        text = f"For {name}, that's {value['denominator_value']:g} {units} across {target} games."
    elif plain:
        text = _plain_comparison(name, sample["directions"], state["comparison"]["split"])
    elif sample["metric"] == "3pa_rate":
        first = f"{value['baseline_numerator']:g} of {value['baseline_denominator']:g} shots"
        second = f"{value['numerator']:g} of {value['denominator_value']:g} shots"
        text = (
            f"{name} took {first} from three across {base} games, versus {second} across {target}."
        )
    else:
        key = sample["metric"]
        metric = COHORT_METRICS.get(key) or RADAR_METRICS[key]
        label = metric.numerator.replace("_", " ")
        units = value["denominator_name"].replace("_", " ")
        text = (
            f"{name} had {value['baseline_numerator']:g} {label} in "
            f"{value['baseline_denominator']:g} {units} across {base} games. "
            f"The comparison covers {value['numerator']:g} {label} in "
            f"{value['denominator_value']:g} {units} across {target} games."
        )
    if value["low_sample_warning"]:
        text += " That's too little evidence to call it a trend."
    return PublishedClaim(authority=sample["authority"], text=text, subject=sample["subject"])


def _plain_comparison(name: str, changes: dict[str, float], split: str) -> str:
    when = "After the All-Star break" if split == "all_star" else "In the later games"
    phrases = {
        "minutes_per_game": (
            "played fewer minutes",
            "played about the same minutes",
            "played more minutes",
        ),
        "points_per_game": (
            "scored less per game",
            "scored as much per game",
            "scored more per game",
        ),
        "3pa_per_game": (
            "took fewer threes per game",
            "took as many threes per game",
            "took more threes per game",
        ),
        "3pa_rate": (
            "took a smaller share of his shots from deep",
            "took the same share of his shots from deep",
            "took a bigger share of his shots from deep",
        ),
    }
    parts = []
    for key, descriptions in phrases.items():
        if key in changes:
            delta = changes[key]
            parts.append(descriptions[0 if delta < 0 else 2 if delta > 0 else 1])
    if len(parts) >= 3:
        first, *rest = parts
        link = (
            "but"
            if changes.get("minutes_per_game", 0) * changes.get("3pa_per_game", 0) < 0
            else "and"
        )
        return f"{when}, {name} {first} {link} {rest[0]}. He " + " and ".join(rest[1:]) + "."
    return f"{when}, {name} " + " and ".join(parts) + "."


def _windows(scope: ResolvedQuery, split: str) -> tuple[dict, dict] | None:
    if split in _SPLITS:
        first, last = _SPLITS[split]
        return {"type": first}, {"type": last}
    if split == "first_last" and scope.comparison:
        counts = {g.window.position: g.window.count for g in scope.comparison.groups if g.window}
        if set(counts) == {"first", "last"} and max(counts.values()) <= 40:
            return {"type": "first_n", "value": counts["first"]}, {
                "type": "last_n",
                "value": counts["last"],
            }
    return None


async def _compare(tools: AnalystTools, windows: tuple[dict, dict]) -> ToolResult:
    scope = tools.scope
    assert scope is not None
    available = available_metrics(tools)
    if len(available) > 3:
        available = {k: v for k, v in available.items() if k.startswith("3pa_")}
    if not available:
        return ToolResult(
            status="unsupported_metric_or_scope", message="Which rate should I compare?"
        )
    call = CohortCall.model_validate(
        {
            "name": "compare_stats",
            "entity_type": "player",
            "entity_id": str(scope.player_ids[0]),
            "baseline_window": windows[0],
            "target_window": windows[1],
            "metrics": list(available),
            "min_sample": {"games": 5, "minutes": 100},
        }
    )
    return await compare_cohorts(tools, call)


async def followup_comparison(tools: AnalystTools, prior: dict[str, Any]) -> ToolResult | None:
    scope = tools.scope
    assert scope is not None
    old = prior.get("scope")
    q = normalize_text(tools.question)
    if (
        not old
        or prior.get("release") != tools.release.version
        or not season_matches(tools)
        or scope.operation_reason
        or scope.requires_clarification
        or scope.comparison
        or scope.threshold
        or scope.periods
        or requested_sources(tools.question)
    ):
        return None
    if re.search(r"\b(?:final score|who won|what was the score)\b", q):
        tools.scope = scope.model_copy(update={"player_ids": []})
        return None
    if not (_FOLLOW.search(q) or phase_only(q)) or len(scope.player_ids) != 1 or scope.stat:
        return None
    cohort = prior.get("comparison")
    if (
        cohort
        and scope.metric in METRICS
        and requested_aggregation(q) != "total"
        and not scope.relative_game_count
        and not re.search(r"\b(?:against|since|before|after|season|playoffs|home|away|road)\b", q)
        and scope.player_ids == old.get("player_ids")
        and scope.opponent_id == old.get("opponent_id")
        and (not scope.date_start or str(scope.date_start) == old.get("date_start"))
        and (not scope.date_end or str(scope.date_end) == old.get("date_end"))
    ):
        filters = cohort["scope"]
        tools.scope = ResolvedQuery.model_validate(
            {
                "intent": scope.intent,
                "data_version": scope.data_version,
                "player_ids": scope.player_ids,
                "metric": scope.metric,
                "operation": "player_metric",
                **filters,
            }
        )
        return await _compare(tools, (cohort["baseline_window"], cohort["target_window"]))
    if old.get("operation") == "player_metric" and old.get("metric") in METRICS and not cohort:
        if scope.operation not in {None, "player_metric", "points_total", "points_average"}:
            return None
        tools.scope = scope.model_copy(
            update={
                "metric": scope.metric or old["metric"],
                "aggregation": requested_aggregation(q)
                or scope.aggregation
                or old.get("aggregation"),
                "operation": "player_metric",
            }
        )
    return None


def _shot_share(tools: AnalystTools, scope: ResolvedQuery) -> ToolResult:
    games = {g.id: g for g in tools.selected_games(scope)}
    rows, _, _ = observed_appearances(tools, scope.player_ids[0], games, scope)
    shots = sum(s.field_goals_attempted for s, _ in rows)
    if not shots:
        return ToolResult(status="no_matching_results", message="No shot attempts to divide by.")
    threes = sum(s.three_pointers_attempted for s, _ in rows)
    share = 100 * threes / shots
    player = rows[0][1]
    evidence = [tools.receipt(games[s.game_id], s, p) for s, p in rows]
    shown = f"{share:.2f}".rstrip("0").rstrip(".")
    claim = tools.claim(
        subject=f"player:{player.id}",
        metric="three_point_attempt_share",
        value=share,
        unit="percent",
        sample=len(rows),
        denominator=len(rows),
        scope=scope,
        statement=(
            f"{player.full_name} took {threes} of {shots} shot attempts from three ({shown}%)."
        ),
        games=[games[s.game_id] for s, _ in rows],
        evidence=evidence,
        eligibility={"attempted": shots, "three_point_attempts": threes},
    )
    return ToolResult(
        status="ok", message="Share of attempts, not accuracy.", claims=[claim], evidence=evidence
    )


async def analysis_result(tools: AnalystTools) -> ToolResult | None:
    scope = tools.scope
    assert scope is not None
    if (
        not season_matches(tools)
        or scope.operation_reason
        or scope.threshold
        or scope.periods
        or requested_sources(tools.question)
        or scope.aggregation == "total"
        or (scope.requires_clarification and scope.clarification_reason != "ambiguous_metric")
    ):
        return None
    if not scope.player_ids and (shift := await hidden_shift(tools)) is not None:
        return shift
    if _DISCOVERY.search(tools.question) or _MATCHUP.search(tools.question):
        return await radar_discovery(tools)
    if len(scope.player_ids) != 1:
        return None
    split = comparison_split(tools)
    if not split:
        if names_three_point_attempt_share(normalize_text(tools.question)) and not scope.comparison:
            return _shot_share(tools, scope)
        return None
    if entry_mode(tools.question, scope) != "investigate" and not (
        split == "first_last" and scope.metric
    ):
        return None
    if scope.comparison and (scope.comparison.filters.window or not available_metrics(tools)):
        return None
    windows = _windows(scope, split)
    if windows is None:
        return ToolResult(
            status="unsupported_metric_or_scope", message="I need two distinct, supported windows."
        )
    if scope.requires_clarification:
        if not (asks_three_volume(normalize_text(tools.question)) or scope.metric):
            return None
        tools.scope = scope.model_copy(
            update={
                "requires_clarification": False,
                "clarification_reason": None,
                "clarification_question": None,
                "clarification_options": [],
            }
        )
    return await _compare(tools, windows)
