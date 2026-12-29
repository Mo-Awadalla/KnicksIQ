"""Rate denominators and comparisons over verified, release-pinned measure sets."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, replace

from app.conversation.measure_calculation import (
    Population,
    _label,
    calculate,
    measured_value,
    sample_label,
)
from app.conversation.measure_request import SHOTS, Measure, MeasureSet
from app.conversation.publication import PublishedClaim
from app.conversation.season_facts import LeagueRate, average, season_facts
from app.services.analyst_tools import AnalystTools
from app.services.evidence_contracts import VerifiedClaim

_LEAGUE_STATS = {"three_pointers": "three_pct", "true_shooting_percentage": "ts"}
_MINUTES = Measure(key="minutes", mode="total")


@dataclass(frozen=True)
class Calculation:
    kind: str
    measures: tuple[Measure, ...]
    above: bool | None

    def inputs(self) -> MeasureSet:
        measures = self.measures
        if self.kind == "per36":
            measures = (*measures, _MINUTES)
        return MeasureSet(measures=measures)


def _name(measure: Measure) -> str:
    if measure.key in SHOTS:
        label = SHOTS[measure.key][1]
        return label if measure.mode == "percentage" else f"{measure.mode} {label}"
    return measure.key.replace("_", " ")


def _comparison(
    measure: Measure,
    value: float,
    baseline: LeagueRate | float | None,
    name: str,
    above: bool | None,
) -> str:
    label = _name(measure)
    rate = f"{value:.1f}% on {label}" if measure.key in SHOTS else f"{value:.1f}% {label}"
    if baseline is None:
        return f"{rate}. I can't verify the {name} average for those games"
    delta = value - (baseline.percent if isinstance(baseline, LeagueRate) else baseline)
    verdict = ""
    if above is not None:
        verdict = "Yes. " if (delta > 0 if above else delta < 0) else "No. "
    if delta == 0:
        return f"{verdict}{rate}, matching the {name} average"
    direction = "above" if delta > 0 else "below"
    gap = f"{abs(delta):.1f}" if abs(delta) >= 0.05 else "less than 0.1"
    unit = "point" if gap == "1.0" else "points"
    displayed = baseline.display if isinstance(baseline, LeagueRate) else baseline
    return (
        f"{verdict}{rate}, {gap} percentage {unit} {direction} "
        f"the {name} average of {displayed:.1f}%"
    )


def _share(measures: tuple[Measure, ...], players: list[VerifiedClaim], team: VerifiedClaim) -> str:
    parts = []
    for measure in measures:
        label = _name(measure)
        total = measured_value(team, measure)
        value: float | None = 0
        for player in players:
            part = measured_value(player, measure)
            if part is None:
                value = None
                break
            value += part
        if total is None or value is None:
            parts.append(f"I can't verify the share of Knicks {label} without all the box scores")
        elif not total:
            parts.append(f"The share is undefined with zero Knicks {label}")
        else:
            share = average(100 * value, total)
            parts.append(f"{share:.1f}% of Knicks {label} ({value} of {total})")
    return "; ".join(parts)


def _result(
    calc: Calculation,
    claim: VerifiedClaim,
    team: VerifiedClaim | None,
    league: Mapping[str, LeagueRate],
) -> str:
    if not claim.sample_size:
        return "No observed appearances" if claim.subject_id != "team:NYK" else "No recorded games"
    if calc.kind == "ratio":
        numerator, denominator = calc.measures
        first, second = measured_value(claim, numerator), measured_value(claim, denominator)
        if first is None or second is None:
            return "I can't verify the ratio without complete box scores"
        if not second:
            return f"The ratio is undefined with zero {_name(denominator)}"
        ratio = first / second
        return f"{ratio:.2f} {_name(numerator)} per {_name(denominator).removesuffix('s')}"
    parts = []
    for measure in calc.measures:
        label = _name(measure)
        value = measured_value(claim, measure)
        if value is None:
            if claim.eligibility.get("missing_box_scores"):
                parts.append(f"I can't verify {label} without complete player box scores")
            elif claim.eligibility.get("box_scores", claim.sample_size) != claim.sample_size:
                parts.append(f"I can't verify {label} without complete team box scores")
            else:
                parts.append(f"No attempts on {label}, so there's no rate to compare")
        elif calc.kind == "per36":
            minutes = measured_value(claim, _MINUTES)
            if minutes:
                parts.append(f"{average(36 * value, minutes):.1f} {label} per 36 minutes")
            else:
                parts.append(f"I can't verify {label} per 36 minutes without minutes played")
        elif calc.kind == "league":
            baseline = league.get(_LEAGUE_STATS.get(measure.key, ""))
            parts.append(_comparison(measure, value, baseline, "league", calc.above))
        else:
            assert team is not None
            parts.append(
                _comparison(measure, value, measured_value(team, measure), "Knicks", calc.above)
            )
    return "; ".join(parts)


def _league_scope(population: Population) -> bool:
    scope = population.scope
    # Only full regular-season league projections are published. A filtered projection
    # is not interchangeable with the league's overall average.
    return (
        scope.season_type == "regular"
        and population.selection is None
        and not (
            scope.opponent_id
            or scope.home_away
            or scope.game_result
            or scope.game_ids
            or scope.date_start
            or scope.date_end
            or scope.relative_game_count
        )
    )


async def rates(
    tools: AnalystTools, calc: Calculation, populations: list[Population], player_ids: list[int]
) -> PublishedClaim:
    spec = calc.inputs()
    claims = await calculate(tools, spec, populations, player_ids)
    teams: list[VerifiedClaim] = []
    league: Mapping[str, LeagueRate] = {}
    if calc.kind in {"team", "share", "combined_share"}:
        # Season shares include team games the player missed. A window specifically
        # defined by his appearances, however, selects exactly those game IDs for both.
        groups = populations
        if populations[0].scope.player_window:
            groups = [
                replace(populations[i % len(populations)], selection=frozenset(c.game_ids or ()))
                for i, c in enumerate(claims)
            ]
        teams = await calculate(tools, spec, groups, [])
    elif calc.kind == "league" and any(_league_scope(pop) for pop in populations):
        league = (await season_facts(tools.db, tools.release)).league_rates
    names = {player.id: player.full_name for _, player in tools.rows}
    sentences = []
    count = len(populations)
    for i, group in enumerate(populations):
        scope = _label(group, tools.release.season)
        if calc.kind == "combined_share":
            subject = " and ".join(names[pid] for pid in player_ids)
            rate = _share(calc.measures, claims[i::count], teams[i])
            sentences.append(f"{subject}, {scope}: {rate}.")
            continue
        for j, pid in enumerate(player_ids or [None]):
            index = i + j * count
            claim = claims[index]
            team = teams[index % len(teams)] if teams else None
            if calc.kind == "share":
                assert team is not None
                rate = _share(calc.measures, [claim], team)
            else:
                rate = _result(calc, claim, team, league if _league_scope(group) else {})
            subject = names[pid] if pid is not None else "Knicks"
            sample = sample_label(claim.sample_size or 0, bool(player_ids))
            sentences.append(f"{subject}, {scope}: {rate} ({sample}).")
    # Bind this rendering to all operands (including the pinned league value), not
    # just the first player's claim. NYK game IDs never stand for league games.
    text = " ".join(sentences)
    sources = claims + teams
    identity = hashlib.sha256((" ".join(c.claim_id for c in sources) + text).encode()).hexdigest()
    return PublishedClaim(
        authority=f"derived:{identity}",
        text=text,
        subject=claims[0].subject_id if len(player_ids) <= 1 else None,
        game_ids=frozenset(gid for claim in sources for gid in claim.game_ids or ()),
    )
