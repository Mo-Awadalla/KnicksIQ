from __future__ import annotations

import re

from app.services.analyst_player_stats import METRICS
from app.services.analyst_tools import AnalystTools
from app.services.evidence_contracts import ToolResult, VerifiedClaim
from app.services.query_operations import normalize_text
from app.services.season_scope import PHASE_LABELS, playoff_round, round_label


def bounded(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text.rfind(" ", 0, limit - 1)
    return text[: cut if cut > 0 else limit - 1] + "\u2026"


def record_statement(tools: AnalystTools, result: ToolResult) -> str | None:
    scope = tools.scope
    if not scope or result.status != "ok" or not result.claims:
        return None
    series = playoff_round(normalize_text(tools.question))
    if (
        scope.opponent_id
        or scope.relative_game_count
        or scope.periods
        or scope.game_result
        or scope.home_away
        or (not series and (scope.date_start or scope.date_end or scope.game_ids))
    ):
        return None
    split = scope.comparison
    if split and split.groups[0].kind != "season_phase":
        return None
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
        if not phase:
            return None
        label = round_label(series) if series else PHASE_LABELS[phase]
        win_unit = "win" if wins.value == 1 else "wins"
        loss_unit = "loss" if losses.value == 1 else "losses"
        parts.append(f"{wins.value} {win_unit} and {losses.value} {loss_unit} in the {label}")
    return f"The Knicks had {', then '.join(parts)} ({tools.release.season})."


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
    if claim.filters.get("comparison_group") in {"regular", "playoffs"}:
        return statement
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
        not game
        and games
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
        return f"{name} had {value} {label}{rate} across {len(games)} appearances {context}."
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
