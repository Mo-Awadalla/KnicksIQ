from __future__ import annotations

import re
from typing import Any

from app.conversation.event_window import report_interval
from app.conversation.publication import PublishedClaim, record_margin
from app.services.analyst_exploration import verified_cohort_answer
from app.services.analyst_player_stats import METRICS
from app.services.analyst_tools import AnalystTools
from app.services.evidence_contracts import ToolResult, VerifiedClaim
from app.services.query_operations import (
    CLOSEST_GAME,
    GAME_CHOICES,
    GAME_SUMMARY_STATS,
    normalize_text,
)
from app.services.query_resolution import ResolvedQuery
from app.services.season_scope import PHASE_LABELS, playoff_round, round_label


def bounded(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text.rfind(" ", 0, limit - 1)
    return text[: cut if cut > 0 else limit - 1] + "\u2026"


async def clarification_question(tools: AnalystTools, result: ToolResult) -> str | None:
    scope = tools.scope
    if not scope:
        return None
    q = normalize_text(tools.question)
    if (
        scope.opponent_id
        and len(scope.periods) == 1
        and len(tools.selected_games(scope)) > 1
        and re.search(r"\b(?:what happened|walk me through|describe)\b", q)
    ):
        return f"Which date against {scope.opponent_id}? I'll check Q{scope.periods[0]}."
    if not scope.requires_clarification or result.message != scope.clarification_question:
        return None
    if re.search(r"\bdroughts?\b", q):
        return (
            "Which game and stretch do you mean? How long without scoring counts as a "
            "drought? The score alone can't prove what cost them the game."
        )
    if scope.clarification_reason == "ambiguous_metric" and not scope.periods:
        example = await report_interval(tools, q)
        if example:
            return example
    if scope.clarification_reason == "ambiguous_game" and (
        CLOSEST_GAME.search(q) or GAME_CHOICES.search(q)
    ):
        games = "\n".join(scope.clarification_options)
        note = "These games tied for the smallest final margin. " if CLOSEST_GAME.search(q) else ""
        return f"{note}Which game did you mean?\n{games}"
    if scope.clarification_reason in {"ambiguous_game", "missing_reference"}:
        opponent = f" against {scope.opponent_id}" if scope.opponent_id else ""
        return f"Which game{opponent} do you mean? A date would help."
    if scope.clarification_reason == "ambiguous_player" and scope.clarification_options:
        return "Which player do you mean: " + " or ".join(scope.clarification_options) + "?"
    if scope.clarification_reason in {"ambiguous_metric", "ambiguous_player", "missing_player"}:
        return scope.clarification_question
    return None


def grouped_claim(
    tools: AnalystTools, result: ToolResult, prior: dict[str, Any]
) -> PublishedClaim | None:
    text = (
        verified_cohort_answer(tools, result)
        or record_statement(tools, result, prior)
        or statline(tools, result)
    )
    if not text:
        return None
    first = result.claims[0]
    return PublishedClaim(
        authority=first.claim_id,
        text=text,
        subject=first.subject_id,
        game_ids=frozenset(game for claim in result.claims for game in claim.game_ids or ()),
        record_margin=record_margin(result.claims),
    )


def statline(tools: AnalystTools, result: ToolResult) -> str | None:
    scope = tools.scope
    if not scope or scope.operation != "player_game_summary" or result.status != "ok":
        return None
    if len(scope.player_ids) != 1 or len(result.claims) != len(GAME_SUMMARY_STATS) + 1:
        return None
    *stats, score = result.claims
    if score.metric_id != "game_score" or not score.game_ids or len(score.game_ids) != 1:
        return None
    player_id = scope.player_ids[0]
    line = []
    for metric, claim in zip(GAME_SUMMARY_STATS, stats, strict=True):
        if (
            claim.subject_id != f"player:{player_id}"
            or claim.metric_id != f"{metric}:game"
            or claim.game_ids != score.game_ids
        ):
            return None
        line.append(f"{claim.value} {metric}")
    name = next(p.full_name for _, p in tools.rows if p.id == player_id)
    return f"{name} had {', '.join(line[:-1])} and {line[-1]}. {score.statement}"


def _split_records(tools: AnalystTools, result: ToolResult) -> str | None:
    scope = tools.scope
    assert scope and scope.comparison
    spec = scope.comparison
    if spec.team_metric not in {"record", "record_and_margin"} or spec.filters.window:
        return None
    width = 3 if spec.team_metric == "record_and_margin" else 2
    if len(result.claims) != width * len(spec.groups):
        return None
    parts = []
    for i, group in enumerate(spec.groups):
        wins, losses, *margin = result.claims[width * i : width * (i + 1)]
        if (
            wins.metric_id != "wins"
            or losses.metric_id != "losses"
            or not wins.game_ids
            or any(
                c.game_ids != wins.game_ids or c.filters.get("comparison_group") != group.key
                for c in (wins, losses, *margin)
            )
        ):
            return None
        n = len(wins.game_ids)
        detail = f"{n} {'game' if n == 1 else 'games'}"
        if margin:
            value = margin[0].value
            if margin[0].metric_id != "margin_per_game" or not isinstance(value, int | float):
                return None
            detail += f", {value:+.1f} average margin"
        parts.append(f"{group.label}: {wins.value}-{losses.value} ({detail}).")
    phase = PHASE_LABELS.get(scope.season_type or "", "archive")
    return f"Knicks, {tools.release.season} {phase}. {' '.join(parts)}"


def _qualifiers(scope: ResolvedQuery) -> str:
    parts = []
    if scope.relative_game_count:
        n = scope.relative_game_count
        parts.append(f"over their {scope.relative_game_position} {n} games")
    if scope.opponent_id:
        parts.append(f"against {scope.opponent_id}")
    if scope.home_away:
        parts.append("at home" if scope.home_away == "home" else "on the road")
    if scope.date_start:
        parts.append(f"from {scope.date_start}")
    if scope.date_end:
        parts.append(f"through {scope.date_end}")
    return "".join(f" {part}" for part in parts)


def _venue_change(
    tools: AnalystTools, prior: dict[str, Any], scope: ResolvedQuery, wins: int, count: int
) -> str:
    previous = prior.get("scope", {})
    venue = previous.get("home_away")
    if (
        not venue
        or not scope.home_away
        or scope.home_away == venue
        or tools.state.get("scope_origin") != "verified_followup"
        or prior.get("release") != tools.release.version
        or previous.get("operation") != "team_record"
        or previous.get("comparison")
    ):
        return ""
    other = ResolvedQuery.model_validate(previous)
    for field in (
        "season_type",
        "opponent_id",
        "date_start",
        "date_end",
        "relative_game_count",
        "relative_game_position",
        "game_result",
        "periods",
    ):
        if getattr(scope, field) != getattr(other, field):
            return ""
    games = tools.considered_games(other)
    if not games:
        return ""
    prior_wins = sum(tools.score(game)[0] > tools.score(game)[1] for game in games)
    difference = wins * len(games) - prior_wins * count
    place = "at home" if venue == "home" else "on the road"
    if not difference:
        return f" That's the same win rate as {place}."
    direction = "higher" if difference > 0 else "lower"
    return f" That's a {direction} win rate than {place}."


def record_statement(tools: AnalystTools, result: ToolResult, prior: dict[str, Any]) -> str | None:
    scope = tools.scope
    if not scope or result.status != "ok" or not result.claims:
        return None
    series = playoff_round(normalize_text(tools.question))
    if scope.periods or scope.game_result:
        return None
    split = scope.comparison
    qualifiers = _qualifiers(scope)
    if (split and (qualifiers or split.filters.window)) or (scope.game_ids and not qualifiers):
        return None
    if split and split.groups[0].kind != "season_phase":
        return _split_records(tools, result)
    if len(result.claims) != (4 if split else 2):
        return None
    parts = []
    for wins, losses in zip(result.claims[::2], result.claims[1::2], strict=True):
        if (
            wins.metric_id != "wins"
            or losses.metric_id != "losses"
            or wins.subject_id != "team:NYK"
            or losses.subject_id != wins.subject_id
            or not wins.game_ids
            or wins.game_ids != losses.game_ids
        ):
            return None
        phase = wins.season_type if split else scope.season_type
        if not phase or (
            scope.relative_game_count and scope.relative_game_count > len(wins.game_ids)
        ):
            return None
        label = round_label(series) if series else PHASE_LABELS[phase]
        win_unit = "win" if wins.value == 1 else "wins"
        loss_unit = "loss" if losses.value == 1 else "losses"
        count = len(wins.game_ids)
        sample = (
            ""
            if scope.relative_game_count
            else f" across {count} {'game' if count == 1 else 'games'}"
        )
        parts.append(
            f"{wins.value} {win_unit} and {losses.value} {loss_unit}{sample} in the {label}"
        )
    text = f"The Knicks had {', then '.join(parts)}{qualifiers} ({tools.release.season})."
    first = result.claims[0]
    if not split and scope.home_away and isinstance(first.value, int):
        text += _venue_change(tools, prior, scope, first.value, len(first.game_ids or ()))
    return text


def _team_stat(scope: ResolvedQuery, claim: VerifiedClaim, phase: str | None) -> str | None:
    if (
        scope.threshold
        or scope.periods
        or scope.game_result
        or scope.comparison
        or scope.operation == "result_split"
    ):
        return None
    n = claim.sample_size
    if (
        not n
        or n != len(claim.game_ids or ())
        or not isinstance(claim.value, int | float)
        or (scope.relative_game_count and scope.relative_game_count > n)
    ):
        return None
    value = claim.value
    match claim.metric_id:
        case "points":
            summary = f"scored {value:g} points"
        case "points_per_game":
            summary = f"averaged {value:.1f} points per game"
        case "points_allowed_per_game":
            summary = f"allowed {value:.1f} points per game"
        case "margin_per_game":
            summary = f"had a {value:+.1f} average margin"
        case "wins" | "losses":
            unit = claim.metric_id
            if value == 1:
                unit = "win" if unit == "wins" else "loss"
            summary = f"had {value:g} {unit}"
        case "games":
            summary = f"played {value:g} {'game' if value == 1 else 'games'}"
        case _:
            return None
    qualifiers = _qualifiers(scope)
    season = f"{claim.season} {phase}" if phase else claim.season
    if not scope.relative_game_count and claim.metric_id != "games":
        qualifiers += f" in {n} games"
    return f"The Knicks {summary}{qualifiers} ({season})."


def fact_statement(tools: AnalystTools, claim: VerifiedClaim) -> str:
    statement = bounded(claim.statement, 400)
    ids = set(claim.game_ids or [])
    games = sorted(
        (game for game in tools.games if game.id in ids),
        key=lambda game: (game.game_date, game.id),
    )
    if len(games) != len(ids):
        raise ValueError("Claim game is outside the resolved release")
    game = games[0] if len(games) == 1 else None
    if claim.metric_id.startswith("cohort:"):
        return claim.statement
    phase = PHASE_LABELS.get(claim.season_type or "")
    if not phase and {g.season_type for g in games} == {"regular", "playoffs"}:
        phase = PHASE_LABELS["combined"]
    series = playoff_round(normalize_text(tools.question))
    if series and claim.season_type == "playoffs":
        phase = round_label(series)
    scope = tools.scope
    if scope and claim.subject_id == "team:NYK" and (not game or claim.metric_id == "games"):
        if text := _team_stat(scope, claim, phase):
            return text
        if (
            phase
            and not (
                scope.date_start
                or scope.date_end
                or scope.home_away
                or scope.opponent_id
                or scope.relative_game_count
                or scope.game_result
            )
            and (
                scope.operation in {"result_split", "period_scoring", "score_threshold"}
                or (scope.comparison and not scope.comparison.filters.window)
            )
        ):
            text = statement.replace("archived game(s)", "games").replace("archived ", "")
            return f"{text.rstrip('.')} ({phase})."
    if claim.metric_id.endswith(":leader") and isinstance(claim.value, dict):
        label = claim.metric_id.partition(":")[0].replace("_", " ")
        key = "total" if "total" in claim.value else "average"
        rate = " per game" if key == "average" else ""
        where = f" in the {phase}" if phase else " across all season phases"
        if not (
            tools.scope
            and (
                tools.scope.date_start
                or tools.scope.date_end
                or tools.scope.opponent_id
                or tools.scope.relative_game_count
                or tools.scope.home_away
                or tools.scope.game_result
                or tools.scope.comparison
            )
        ):
            verb = "tied for the Knicks lead" if "tied for" in statement else "led the Knicks"
            return (
                f"{claim.value['name']} {verb} with {claim.value[key]:g} {label}{rate} "
                f"in {len(games)} appearances{where} ({claim.season})."
            )
    metric, _, aggregation = claim.metric_id.partition(":")
    if (
        claim.filters.get("comparison_group")
        and phase
        and claim.subject_id
        and claim.subject_id.startswith("player:")
        and aggregation in {"total", "average"}
        and metric in METRICS
        and isinstance(claim.value, int | float)
        and not any(claim.filters.get(k) for k in ("opponent_id", "home_away", "game_result"))
        and scope
        and scope.comparison
        and not scope.comparison.filters.window
        and not (scope.date_start or scope.date_end)
    ):
        group = next(
            g for g in scope.comparison.groups if g.key == claim.filters["comparison_group"]
        )
        player_id = int(claim.subject_id.partition(":")[2])
        name = next(p.full_name for _, p in tools.rows if p.id == player_id)
        label = metric.replace("_", " ")
        line = (
            f"averaged {claim.value:.1f} {label}"
            if aggregation == "average"
            else f"had {claim.value:g} total {label}"
        )
        if group.kind == "season_phase":
            return f"In the {phase}, {name} {line} in {len(games)} games."
        return f"{group.label}: {name} {line} ({len(games)} appearances, {phase})."
    if (
        games
        and (
            not game
            or aggregation == "average"
            and phase
            or (
                scope
                and not scope.date_start
                and not scope.date_end
                and not scope.relative_game_count
                and not scope.opponent_id
                and re.search(r"\bseason\b", tools.question, re.I)
            )
        )
        and claim.subject_id
        and claim.subject_id.startswith("player:")
        and aggregation in {"average", "total"}
        and isinstance(claim.value, int | float)
        and claim.sample_size == len(games)
        and not (claim.window or {}).get("kind")
        and not claim.filters.get("periods")
        and not claim.filters.get("comparison_group")
        and metric in METRICS
    ):
        player_id = int(claim.subject_id.partition(":")[2])
        name = next(p.full_name for _, p in tools.rows if p.id == player_id)
        phase = f"the {phase}" if phase else "the archive"
        label = {"three_pointers_made": "made threes", "plus_minus": "plus-minus"}.get(
            metric, metric
        )
        rate = " per game" if aggregation == "average" else ""
        value = f"{claim.value:.1f}" if aggregation == "average" else f"{claim.value:g}"
        filters = []
        if opponent := claim.filters.get("opponent_id"):
            filters.append(f"against {opponent}")
        if venue := claim.filters.get("home_away"):
            filters.append("at home" if venue == "home" else "on the road")
        if outcome := claim.filters.get("game_result"):
            filters.append("in wins" if outcome == "W" else "in losses")
        if tools.scope and (
            tools.scope.date_start
            or tools.scope.date_end
            or tools.scope.relative_game_count
            or tools.scope.comparison
        ):
            filters.append(f"from {games[0].game_date} to {games[-1].game_date}")
        context = " ".join([f"in {phase} ({claim.season})", *filters])
        unit = "appearance" if game else "appearances"
        verb = "averaged" if rate else "had"
        return f"{name} {verb} {value} {label}{rate} across {len(games)} {unit} {context}."
    game_bound = (
        game is not None
        and str(game.game_date) in statement
        and all(
            re.search(rf"\b{re.escape(team)}\b", statement)
            for team in (game.away_team_id, game.home_team_id)
        )
    )
    context = []
    if not game_bound:
        if claim.season not in statement:
            context.append(claim.season)
        phase = phase or "all season phases"
        if phase.casefold() not in statement.casefold():
            context.append(phase)
    if game is not None:
        if not game_bound:
            context.append(f"{game.game_date}, {game.away_team_id} at {game.home_team_id}")
    elif games:
        opponents = sorted(
            {
                game.away_team_id if game.home_team_id == "NYK" else game.home_team_id
                for game in games
            }
        )
        opponents_label = (
            ", ".join(opponents) if len(opponents) <= 3 else f"{len(opponents)} opponents"
        )
        context.append(f"{len(games)} games against {opponents_label}")
        context.append(f"{games[0].game_date} to {games[-1].game_date}")
    for key, labels in (
        ("home_away", {"home": "home games", "away": "away games"}),
        ("game_result", {"win": "wins", "loss": "losses"}),
    ):
        value = claim.filters.get(key)
        if value in labels:
            context.append(labels[value])
    periods = claim.filters.get("periods")
    if periods:
        context.append("periods " + ", ".join(str(period) for period in periods))
    window = claim.window or {}
    for position in ("first", "last"):
        count = window.get(f"{position}_n")
        if count is not None:
            basis = window.get("basis", "games").replace("_", " ")
            context.append(f"{position} {count} {basis}")
    if window.get("all_star_break") in {"before", "after"}:
        context.append(f"{window['all_star_break']} the All-Star break")
    return f"{statement.rstrip('.')} ({'; '.join(context)})." if context else statement
