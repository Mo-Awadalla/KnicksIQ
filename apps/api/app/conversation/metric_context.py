from __future__ import annotations

import re
from typing import Any

from app.conversation.publication import PublishedClaim
from app.services.analyst_discovery import BOX_STATS, box_line
from app.services.analyst_dispatch import season_matches
from app.services.analyst_player_stats import observed_appearances
from app.services.analyst_stat_metrics import METRICS, RADAR_METRICS, summarize
from app.services.analyst_tools import AnalystTools
from app.services.evidence_contracts import Candidate, SampleFloor, ToolResult, VerifiedClaim
from app.services.query_operations import normalize_text
from app.services.query_resolution import ResolvedQuery
from app.services.season_scope import PHASE_LABELS, phase_only

_MEANING = re.compile(
    r"(?:why (?:is|was) (?:that|this|it) (?:interesting|important|notable|surprising)|"
    r"why (?:does|did) (?:that|this|it) matter|what does (?:that|this|it) (?:mean|tell us))"
)
_PROOF = re.compile(
    r"^(?:does|did|would|can|is) (?:this|that|it) (?:prove|mean|show|proof|enough)\b"
    r".*\b(?:better|worse|improv\w+|declin\w+|a trend|a fluke)\b"
)
_LIVE = re.compile(r"\b(?:injur\w*|hurt|healthy|out today|playing tonight)\b")
_PERFORMANCE = re.compile(r"\bhow (?:did|has) (?:he|him)\b.*\b(?:do|play|perform|fare)\b")


def _mixed_phase(question: str) -> bool:
    clauses = re.split(r"\b(?:and|but|also)\b", question)
    return len(clauses) == 2 and any(
        _LIVE.search(a)
        and _PERFORMANCE.search(b)
        and re.search(r"\b(?:playoffs?|postseason|regular season)\b", b)
        and not _LIVE.search(b)
        for a, b in (clauses, clauses[::-1])
    )


def metric_question(message: str) -> bool:
    q = normalize_text(message)
    return bool(_MEANING.fullmatch(q) or _PROOF.search(q) or phase_only(q) or _mixed_phase(q))


def short_average(claim: VerifiedClaim) -> dict[str, Any] | None:
    count = claim.sample_size
    if (
        claim.subject_id
        and claim.subject_id.startswith("player:")
        and claim.metric_id.endswith(":average")
        and count
        and count == claim.denominator
        and count < SampleFloor().games
    ):
        return {
            "authority": claim.claim_id,
            "subject": claim.subject_id,
            "count": count,
            "measure": claim.metric_id.partition(":")[0].replace("_", " "),
        }
    return None


_BOX_METRICS = {f"{stat}_per_game": METRICS[f"{stat}_per_game"] for stat in BOX_STATS}


def discovery_state(
    tools: AnalystTools, candidate: Candidate, claim: VerifiedClaim | None
) -> dict[str, Any]:
    seen = tools.state.get("delivered_fact_ids", [])
    state: dict[str, Any] = {
        "delivered_fact_ids": [*seen[-9:], candidate.fact_id],
        "last_subjects": [candidate.subject_id],
    }
    if claim and claim.metric_id == "box_score" and isinstance(claim.value, dict):
        state["sample"] = {
            "subject": claim.subject_id,
            "authority": claim.claim_id,
            "reply_id": tools.request_id,
            "metric": "box_score",
            "values": {**claim.value, "sample_size_games": 1, "low_sample_warning": True},
        }
    return state


def sample_population(name: str, sample: dict[str, Any]) -> str:
    value = sample["values"]
    n = value["sample_size_games"]
    if sample["metric"] == "box_score":
        if n == 1:
            return f"{name} had {box_line(value)} in that game."
        return f"{name} averaged {box_line(value)} across {n} appearances."
    units = value["denominator_name"].replace("_", " ")
    return f"For {name}, that's {value['denominator_value']:g} {units} across {n} games."


def _explain(sample: dict[str, Any], name: str, question: str) -> str:
    value = sample["values"]
    key = sample["metric"]
    count = value["sample_size_games"]
    if key == "box_score":
        if _PROOF.search(question):
            limit = "That's a small sample. " if value["low_sample_warning"] else ""
            return (
                f"No. {limit}{name}'s box score alone doesn't show improvement. "
                "Compare similar minutes, opponents and responsibilities first."
            )
        if count == 1 and value["assists"] and not value["turnovers"]:
            return (
                f"{name} set up {value['assists']} made "
                f"{'basket' if value['assists'] == 1 else 'baskets'} without a turnover. "
                "His point total misses that part of his contribution."
            )
        return (
            sample_population(name, sample)
            + " The scoring alone misses his work on the boards and as a passer."
        )
    label = (METRICS.get(key) or RADAR_METRICS[key]).name.lower()
    if _PROOF.search(question):
        limit = (
            "That's a small sample." if value["low_sample_warning"] else "That's just one measure."
        )
        return (
            f"No. {name}'s {label} covers {count} games. {limit} "
            "It doesn't tell us about his defense, role or overall play."
        )
    delta = value.get("delta")
    if delta is None:
        text = f"That's {name}'s {label} over {count} games."
    elif key == "ft_rate":
        change = "fewer" if delta < 0 else "more" if delta > 0 else "as many"
        text = (
            f"{name} took {change} free throws for the same number of shots from the floor. "
            "That's about getting to the line, not making free throws."
        )
    elif key == "3pa_rate":
        change = "a smaller" if delta < 0 else "a bigger" if delta > 0 else "the same"
        text = (
            f"{name} took {change} share of his shots from deep. "
            "That tells us where he shot from, not how well he shot."
        )
    else:
        change = "went down" if delta < 0 else "went up" if delta > 0 else "held steady"
        text = f"{name}'s {label} {change}."
    if key == "efg_pct":
        text += " That measure gives extra credit for made threes."
    if value["low_sample_warning"]:
        text += " The sample is too small to draw a firm conclusion."
    return text


async def metric_followup(
    tools: AnalystTools, prior: dict[str, Any]
) -> tuple[PublishedClaim, dict[str, Any]] | ToolResult | None:
    scope = tools.scope
    if not scope or not season_matches(tools) or prior.get("release") != tools.release.version:
        return None
    question = normalize_text(tools.question)
    if not metric_question(question):
        return None
    recent = prior.get("short_average")
    if recent and _PROOF.search(question):
        player_id = int(recent["subject"].partition(":")[2])
        if scope.player_ids and scope.player_ids != [player_id]:
            return None
        name = next(p.full_name for _, p in tools.rows if p.id == player_id)
        count = recent["count"]
        unit = "appearance" if count == 1 else "appearances"
        return PublishedClaim(
            authority=recent["authority"],
            subject=recent["subject"],
            text=(
                f"No. {name}'s average for {recent['measure']} covers {count} {unit}. "
                "That's too small a sample to call a trend. Compare a longer stretch "
                "with similar minutes and opponents."
            ),
        ), prior
    sample = prior.get("sample")
    if not sample:
        return None
    player_id = int(sample["subject"].partition(":")[2])
    if scope.player_ids and scope.player_ids != [player_id]:
        return None
    if _MEANING.fullmatch(question) or _PROOF.search(question):
        name = next(p.full_name for _, p in tools.rows if p.id == player_id)
        return PublishedClaim(
            authority=sample["authority"],
            subject=sample["subject"],
            text=_explain(sample, name, question),
        ), prior
    if (
        not scope.season_type
        or scope.periods
        or scope.relative_game_count
        or scope.stat
        or scope.comparison
        or scope.threshold
        or scope.metric
    ):
        return None
    mixed = _mixed_phase(question)
    if scope.operation_reason and not mixed:
        return None
    phase = scope.season_type
    target = ResolvedQuery(
        intent=scope.intent,
        data_version=tools.release.version,
        season_type=phase,
        player_ids=[player_id],
        opponent_id=scope.opponent_id,
        home_away=scope.home_away,
        game_result=scope.game_result,
    )
    games = {g.id: g for g in tools.selected_games(target) if g.status == "final"}
    observed, _, _ = observed_appearances(tools, player_id, games)
    key = sample["metric"]
    metrics = _BOX_METRICS if key == "box_score" else {key: METRICS.get(key) or RADAR_METRICS[key]}
    rows = [stat for stat, _ in observed]
    summaries = await summarize(tools, {phase: rows}, player_id, metrics) if rows else None
    if not summaries or any(summaries[phase][k] is None for k in metrics):
        return ToolResult(
            status="no_matching_results",
            message="No usable sample for that measure here. Do not substitute a different stat.",
        )
    totals = summaries[phase]
    name = observed[0][1].full_name
    n = totals["appearances"]
    floor = SampleFloor(minutes=100)
    small = n < floor.games or totals["minutes"] < floor.minutes
    label = PHASE_LABELS[phase]
    if target.opponent_id:
        label += f" against {target.opponent_id}"
    if target.home_away:
        label += " at home" if target.home_away == "home" else " on the road"
    if target.game_result:
        label += " in wins" if target.game_result == "W" else " in losses"
    text = "I can't verify his current injury status. " if mixed else ""
    if key == "box_score":
        measured = {stat: totals[f"{stat}_per_game"] for stat in BOX_STATS}
        values: dict[str, Any] = {stat: round(v, 1) for stat, v in measured.items()}
        if n == 1:
            text += (
                f"In the {label}, {name} had {box_line(values)} in his only observed appearance."
            )
        else:
            text += f"In the {label}, {name} averaged {box_line(values)} across {n} appearances."
        denominator, numerator, units = n, None, "box score per appearance"
    else:
        metric = metrics[key]
        measured = totals[key]
        denominator = totals[metric.denominator]
        numerator = totals[metric.numerator]
        units = metric.name
        small = small or (metric.scale == 100 and denominator < 25)
        unit = "%" if metric.scale == 100 and key != "ft_rate" else ""
        display = f"{measured:.2f}".rstrip("0").rstrip(".")
        text += (
            f"In the {label}, {name}'s {metric.name.lower()} was {display}{unit} "
            f"over {n} games ({totals['minutes']:.1f} minutes"
        )
        if metric.denominator == "field_goals_attempted":
            text += f", {denominator} shots"
        text += ")."
        values = {
            "denominator_value": denominator,
            "numerator": numerator,
            "denominator_name": metric.denominator,
        }
    if small:
        text += " That's a small sample."
    claim = tools.claim(
        subject=sample["subject"],
        metric=key,
        value=measured,
        unit=units,
        games=[games[row.game_id] for row in rows],
        scope=target,
        sample=n,
        denominator=denominator,
        numerator=numerator,
        statement=text,
        evidence=[tools.receipt(games[s.game_id], s, p) for s, p in observed],
    )
    data = {
        "release": tools.release.version,
        "scope_origin": "verified_followup",
        "scope": target.model_dump(mode="json", exclude_defaults=True),
        "sample": {
            "subject": sample["subject"],
            "authority": claim.claim_id,
            "metric": key,
            "reply_id": tools.request_id,
            "values": {
                "sample_size_games": n,
                "low_sample_warning": small,
                **values,
            },
        },
    }
    if prior.get("last_subjects") == [sample["subject"]]:
        data["last_subjects"] = prior["last_subjects"]
        data["delivered_fact_ids"] = prior["delivered_fact_ids"]
    return PublishedClaim(
        authority=claim.claim_id,
        subject=sample["subject"],
        text=text,
        game_ids=frozenset(claim.game_ids or ()),
    ), data
