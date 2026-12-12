"""Resolve a pair of stat windows against the same filtered, release-scoped archive."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

from app.models.box_score import PlayerGameStat, TeamGameStat
from app.models.game import Game
from app.models.player import Player
from app.services.analyst_player_stats import observed_appearances
from app.services.analyst_provenance import team_stat_projection
from app.services.analyst_team_splits import capture_row_evidence
from app.services.evidence_contracts import CohortCall, Evidence, StatWindow, ToolResult
from app.services.query_comparison_specs import ComparisonFilters
from app.services.query_comparisons import all_star_break
from sqlalchemy import select

if TYPE_CHECKING:
    from app.services.analyst_tools import AnalystTools

Stat = PlayerGameStat | TeamGameStat


@dataclass(frozen=True)
class StatPopulations:
    baseline: list[Stat]
    target: list[Stat]
    games: dict[int, Game]
    player: Player | None
    limitations: list[str]

    def receipts(self, tools: AnalystTools) -> list[Evidence]:
        evidence = []
        for stat in (
            self.baseline if len(self.games) == len(self.baseline) else self.baseline + self.target
        ):
            game = self.games[stat.game_id]
            if isinstance(stat, PlayerGameStat):
                evidence.append(tools.receipt(game, stat, self.player))
            else:
                evidence.append(
                    capture_row_evidence(
                        tools,
                        game,
                        stat,
                        collection="team_game_stats",
                        canonical_id=f"team_box:{game.nba_game_id}:{stat.team_id}",
                        project=team_stat_projection,
                    )
                )
        return evidence


def _select(
    window: StatWindow,
    rows: list[Stat],
    games: dict[int, Game],
    boundary: tuple[date | None, date | None],
) -> list[Stat]:
    kind, value = window.type, window.value
    if kind == "season":
        return rows
    if isinstance(value, int):
        if len(rows) < value:
            return []
        return rows[:value] if kind == "first_n" else rows[-value:]
    if isinstance(value, tuple):
        start, end = map(date.fromisoformat, value)
        return [r for r in rows if start <= games[r.game_id].game_date <= end]
    before, after = boundary
    if kind == "pre_asb" and before:
        return [r for r in rows if games[r.game_id].game_date <= before]
    if kind == "post_asb" and after:
        return [r for r in rows if games[r.game_id].game_date >= after]
    if kind in {"home", "away"}:
        return [r for r in rows if (games[r.game_id].home_team_id == "NYK") == (kind == "home")]
    if kind in {"wins", "losses"}:
        filters = ComparisonFilters(game_result="W" if kind == "wins" else "L")
        return [
            r
            for r in rows
            if games[r.game_id].home_score != games[r.game_id].away_score
            and filters.admits(games[r.game_id])
        ]
    return []


async def populations(
    tools: AnalystTools,
    call: CohortCall,
    filters: ComparisonFilters,
    archive: list[Game],
) -> StatPopulations | ToolResult:
    opponents = set(call.opponent_filter.team_ids)
    if opponents:
        available = {t for g in archive for t in (g.home_team_id, g.away_team_id)} - {"NYK"}
        if not opponents <= available or (
            filters.opponent_id and opponents != {filters.opponent_id}
        ):
            return ToolResult(
                status="unsupported_metric_or_scope", message="Invalid opponent scope."
            )
    games = {
        g.id: g
        for g in archive
        if filters.admits(g)
        and (
            call.split == "opponents"
            or not opponents
            or g.home_team_id in opponents
            or g.away_team_id in opponents
        )
    }
    rows: list[Stat]
    player = None
    limitations = ["Available archive only; no causal inference."]
    if call.entity_type == "player":
        observed, absent, zero_minutes = observed_appearances(tools, int(call.entity_id), games)
        rows = [stat for stat, _ in observed if stat.team_id == "NYK"]
        if observed:
            player = observed[0][1]
        if absent or zero_minutes:
            limitations.append(
                f"Excluded {len(absent)} games without a player row and {zero_minutes} DNPs."
            )
    else:
        rows = list(
            await tools.db.scalars(
                select(TeamGameStat).where(
                    TeamGameStat.release_id == tools.release.id,
                    TeamGameStat.team_id == "NYK",
                    TeamGameStat.game_id.in_(games.keys()),
                )
            )
        )
        if len(rows) != len(games):
            return ToolResult(
                status="incomplete_coverage", message="Missing Knicks team box scores."
            )
    if not rows:
        return ToolResult(status="no_matching_results", message="No observed games in scope.")
    rows.sort(key=lambda r: (games[r.game_id].game_date, games[r.game_id].nba_game_id, r.game_id))
    boundary = (
        all_star_break(archive)
        if any(
            w.type in {"pre_asb", "post_asb"} for w in (call.baseline_window, call.target_window)
        )
        else (None, None)
    )
    baseline = _select(call.baseline_window, rows, games, boundary)
    if call.split == "opponents":
        target = [
            row
            for row in rows
            if games[row.game_id].home_team_id in opponents
            or games[row.game_id].away_team_id in opponents
        ]
    else:
        target = _select(call.target_window, rows, games, boundary)
    if not baseline or not target:
        return ToolResult(status="incomplete_coverage", message="Both windows need full counts.")
    selected = {r.game_id: games[r.game_id] for r in baseline}
    if call.baseline_window.type == "season":
        if len(target) == len(baseline):
            return ToolResult(
                status="unsupported_metric_or_scope", message="Identical populations."
            )
        limitations.append("The scoped season baseline includes the target games.")
    else:
        if any(r.game_id in selected for r in target):
            return ToolResult(status="unsupported_metric_or_scope", message="The windows overlap.")
        selected.update((r.game_id, games[r.game_id]) for r in target)
    return StatPopulations(baseline, target, selected, player, limitations)
