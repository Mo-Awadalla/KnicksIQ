from __future__ import annotations

from dataclasses import dataclass

from app.conversation.measure_request import SHOTS, Measure, MeasureSet
from app.models.box_score import PlayerGameStat, TeamGameStat
from app.models.game import Game
from app.services.analyst_player_stats import observed_appearances
from app.services.analyst_provenance import team_stat_projection
from app.services.analyst_scope import window_games
from app.services.analyst_team_splits import capture_row_evidence
from app.services.analyst_tools import AnalystTools
from app.services.evidence_contracts import VerifiedClaim
from app.services.query_resolution import ResolvedQuery
from app.services.season_scope import PHASE_LABELS
from basketball_core.analytics.calculations import aggregate_rows
from basketball_core.analytics.registry import STAT_REGISTRY
from sqlalchemy import select


@dataclass(frozen=True)
class Population:
    label: str
    scope: ResolvedQuery
    selection: frozenset[int] | None = None
    baseline: str | None = None
    team: str = "NYK"


METRIC_LABELS = {"three_pointers_made": "made three-pointers"}
_RESULT_LABELS = {"win_percentage": "win", "loss_percentage": "loss"}
_SCORE_MEASURES = frozenset(
    {"points", "points_allowed", "margin", "record", "games", *_RESULT_LABELS}
)


def measured_value(claim: VerifiedClaim, measure: Measure) -> float | None:
    """Only a fully observed measure can be an operand; zero is a valid value."""
    if not claim.sample_size or claim.eligibility.get("missing_box_scores"):
        return None
    if (
        measure.key not in _SCORE_MEASURES
        and claim.subject_id
        and claim.subject_id.startswith("team:")
        and claim.eligibility.get("box_scores") != claim.sample_size
    ):
        return None
    assert isinstance(claim.value, dict)
    field = claim.value.get(f"{measure.key}:{measure.mode}")
    if not field or not field["denominator"]:
        return None
    value = field["value"]
    if isinstance(value, dict):
        value = value.get("percent")
    return value if isinstance(value, int | float) else None


def sample_label(count: int, player: bool) -> str:
    unit = "appearance" if player else "game"
    return f"{count} {unit}{'' if count == 1 else 's'}"


def record_label(wins: int, count: int) -> str:
    losses = count - wins
    win = "win" if wins == 1 else "wins"
    loss = "loss" if losses == 1 else "losses"
    return f"{wins} {win} and {losses} {loss}"


def _label(population: Population, season: str) -> str:
    scope = population.scope
    parts = [PHASE_LABELS.get(scope.season_type or "", "archive")]
    if scope.opponent_id:
        parts.append(f"against {scope.opponent_id}")
    if scope.home_away:
        parts.append("at home" if scope.home_away == "home" else "away")
    if scope.game_result:
        parts.append("in wins" if scope.game_result == "W" else "in losses")
    if population.label:
        parts.append(population.label)
    if scope.date_start:
        parts.append(f"from {scope.date_start}")
    if scope.date_end and scope.date_end != scope.date_start:
        parts.append(f"through {scope.date_end}")
    if scope.relative_game_count:
        basis = sample_label(scope.relative_game_count, scope.player_window)
        parts.append(f"{scope.relative_game_position} {basis}")
    return " ".join(parts) + f" ({season})"


def _value(
    measure: Measure,
    rows: list[PlayerGameStat | TeamGameStat],
    scores: list[tuple[int, int]],
    *,
    player: bool,
) -> tuple[str, object, int]:
    key, mode = measure.key, measure.mode
    count = len(rows) if player or key not in _SCORE_MEASURES else len(scores)
    if key == "games":
        return sample_label(count, player), count, count
    if key == "record" or key in _RESULT_LABELS:
        wins = sum(a > b for a, b in scores)
        losses = count - wins
        if key == "record":
            return record_label(wins, count), {"wins": wins, "losses": losses}, count
        result = _RESULT_LABELS[key]
        hits = wins if result == "win" else losses
        pct = 100 * hits / count
        return f"{pct:.1f}% {result} percentage ({hits} of {count})", pct, count
    if key in {"true_shooting_percentage", "effective_field_goal_percentage"}:
        pct = aggregate_rows(rows, [key])[key]
        label = STAT_REGISTRY[key].label.lower()
        text = f"{pct:.1f}% {label}" if pct is not None else f"no attempts for {label}"
        return text, {"percent": pct}, count
    if key in SHOTS:
        label = SHOTS[key][1]
        if mode in {"made", "made_average", "attempted", "attempted_average"}:
            made = mode in {"made", "made_average"}
            action = "made" if made else "attempted"
            total = sum(getattr(row, f"{key}_{action}") for row in rows)
            if made and key == "three_pointers":
                label = "threes"
            if mode in {"made_average", "attempted_average"}:
                average = total / count
                return f"{average:.1f} {action} {label} per game", average, count
            return f"{total} {action} {label}", total, count
        makes = sum(getattr(row, f"{key}_made") for row in rows)
        attempts = sum(getattr(row, f"{key}_attempted") for row in rows)
        pct = 100 * makes / attempts if attempts else None
        text = (
            f"{pct:.1f}% on {label} ({makes} of {attempts})"
            if pct is not None
            else f"no attempts on {label}, so no percentage"
        )
        return text, {"percent": pct, "made": makes, "attempted": attempts}, attempts
    if not player and key in {"points", "points_allowed", "margin"}:
        total = sum(
            a if key == "points" else b if key == "points_allowed" else a - b for a, b in scores
        )
    else:
        total = sum(getattr(row, key) for row in rows)
    label = METRIC_LABELS.get(key, key.replace("_", " "))
    if mode == "average":
        average = total / count
        return f"{average:.1f} {label} per game", average, count
    return f"{total:g} total {label}", total, count


def final_games(tools: AnalystTools, scope: ResolvedQuery) -> list[Game]:
    """A scheduled game must not consume a slot in a first/last games window."""
    team_window = scope.relative_game_count and not scope.player_window
    pool = scope.model_copy(update={"relative_game_count": None}) if team_window else scope
    games = [
        game
        for game in tools.selected_games(pool)
        if game.status == "final" and game.home_score != game.away_score
    ]
    return window_games(games, scope) if team_window else games


async def calculate(
    tools: AnalystTools, spec: MeasureSet, populations: list[Population], player_ids: list[int]
) -> list[VerifiedClaim]:
    keys = {m.key for m in spec.measures}
    groups = [
        {
            game.id: game
            for game in final_games(tools, pop.scope)
            if pop.selection is None or game.id in pop.selection
        }
        for pop in populations
    ]
    team_box: dict[tuple[int, str], TeamGameStat] = {}
    if not player_ids and keys - _SCORE_MEASURES:
        ids = set().union(*groups)
        if ids:
            team_box = {
                (row.game_id, row.team_id): row
                for row in (
                    await tools.db.scalars(
                        select(TeamGameStat).where(
                            TeamGameStat.release_id == tools.release.id,
                            TeamGameStat.team_id.in_({pop.team for pop in populations}),
                            TeamGameStat.game_id.in_(ids),
                        )
                    )
                ).all()
            }
    names = {p.id: p.full_name for _, p in tools.rows}
    claims = []
    for pid in player_ids or [None]:
        for population, games in zip(populations, groups, strict=True):
            if pid is not None:
                selected, absent, _ = observed_appearances(tools, pid, games, population.scope)
                coverage: dict[str, object] = {"appearance": "minutes > 0"}
                if absent and not population.scope.player_window:
                    coverage["missing_box_scores"] = len(absent)
                rows: list[PlayerGameStat | TeamGameStat] = [stat for stat, _ in selected]
                measured_games = [games[stat.game_id] for stat, _ in selected]
                receipts = [
                    tools.receipt(games[stat.game_id], stat, player) for stat, player in selected
                ]
                name, subject, count = names[pid], f"player:{pid}", len(rows)
            else:
                team = population.team
                rows = [team_box[gid, team] for gid in games if (gid, team) in team_box]
                coverage = {"game": "final archived Knicks game"}
                if keys - _SCORE_MEASURES:
                    coverage["box_scores"] = len(rows)
                measured_games = list(games.values())
                receipts = [tools.receipt(game) for game in measured_games]
                receipts.extend(
                    capture_row_evidence(
                        tools,
                        games[row.game_id],
                        row,
                        collection="team_game_stats",
                        canonical_id=f"team:{games[row.game_id].nba_game_id}:{row.team_id}",
                        project=team_stat_projection,
                    )
                    for row in rows
                )
                name = "Knicks" if team == "NYK" else team
                subject, count = f"team:{team}", len(games)
            scores = [tools.score(game) for game in measured_games] if pid is None else []
            if population.team != "NYK":
                scores = [(other, own) for own, other in scores]
            stats = []
            values: dict[str, object] = {}
            for measure in spec.measures:
                field = f"{measure.key}:{measure.mode}"
                observed_count = (
                    count if pid is not None or measure.key in _SCORE_MEASURES else len(rows)
                )
                if not observed_count:
                    values[field] = {"value": None, "denominator": 0}
                    if count:
                        stats.append(f"no archived {measure.key.replace('_', ' ')} data")
                    continue
                text, value, denominator = _value(measure, rows, scores, player=pid is not None)
                values[field] = {"value": value, "denominator": denominator}
                if pid is None and observed_count != count:
                    text += f" across {sample_label(observed_count, False)} with a team box score"
                if measure.key != "games" or len(spec.measures) == 1:
                    stats.append(text)
            heading = f"{name}, {_label(population, tools.release.season)}"
            if not count:
                unit = "appearances" if pid is not None else "games"
                statement = f"{heading}: no observed {unit} match this scope."
            elif keys == {"games"}:
                statement = f"{heading}: {stats[0]}."
            else:
                statement = (
                    f"{heading}: {'; '.join(stats)} ({sample_label(count, pid is not None)})."
                )
            missing = coverage.get("missing_box_scores")
            if isinstance(missing, int):
                statement += f" Player box scores missing for {sample_label(missing, False)}."
            claims.append(
                tools.claim(
                    subject=subject,
                    metric="measure_set",
                    value=values,
                    unit="box score",
                    games=measured_games,
                    evidence=receipts or [tools.receipt(game) for game in games.values()],
                    statement=statement,
                    scope=population.scope,
                    sample=count,
                    denominator=None,
                    baseline=[population.baseline] if population.baseline else None,
                    eligibility=coverage,
                )
            )
    return claims
