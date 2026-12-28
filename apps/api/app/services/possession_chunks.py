"""Sequence-aware possession and event-window chunks from cached play-by-play."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.services.event_scores import cumulative_score


@dataclass(frozen=True)
class PossessionChunk:
    chunk_id: str
    game_id: int
    text: str
    metadata: dict[str, Any]
    rows: list[dict[str, Any]]


_CONTINUATION_TYPES = {"free_throw", "foul", "period_end", "substitution", "timeout"}


def _event_row(
    event: Any,
    *,
    score_before: tuple[int, int],
) -> dict[str, Any]:
    home_score, away_score = cumulative_score(event, score_before)
    return {
        "event_id": event.id,
        "sequence": event.sequence,
        "period": event.period,
        "clock": event.clock,
        "team_id": event.team_id,
        "player_id": event.player_id,
        "player_name": event.player_name,
        "event_type": event.event_type,
        "description": event.description,
        "home_score": home_score,
        "away_score": away_score,
        "score_margin": home_score - away_score,
        "score_before": {"home": score_before[0], "away": score_before[1]},
        "score_after": {"home": home_score, "away": away_score},
    }


def _chunk_text(
    game: Any,
    rows: list[dict[str, Any]],
    *,
    unit_type: str,
    possession_result: str | None,
) -> str:
    opponent = game.home_team_id if game.away_team_id == "NYK" else game.away_team_id
    before = rows[0]["score_before"]
    after = rows[-1]["score_after"]
    lines = [
        f"{game.game_date} vs {opponent}, Q{rows[0]['period']} "
        f"{rows[0]['clock']}-{rows[-1]['clock']}.",
        f"The {unit_type.replace('_', ' ')} began at "
        f"{game.away_team_id} {before['away']}-{before['home']} {game.home_team_id} "
        f"and ended at {game.away_team_id} {after['away']}-{after['home']} "
        f"{game.home_team_id}.",
    ]
    lines.extend(
        f"Q{row['period']} {row['clock']} {row['team_id'] or '-'} "
        f"{row['player_name'] or ''}: {row['description']}".strip()
        for row in rows
        if row["description"]
    )
    if possession_result:
        lines.append(f"Sequence result: {possession_result}.")
    return "\n".join(lines)


def _metadata(
    game: Any,
    possession_index: int,
    rows: list[dict[str, Any]],
    *,
    unit_type: str,
    possession_result: str | None,
) -> dict[str, Any]:
    player_ids = sorted({row["player_id"] for row in rows if row["player_id"] is not None})
    player_names = sorted({row["player_name"] for row in rows if row["player_name"]})
    team_ids = sorted({row["team_id"] for row in rows if row["team_id"]})
    offense_team_id = next(
        (
            row["team_id"]
            for row in rows
            if row["team_id"]
            and row["event_type"] not in {"period_start", "period_end", "substitution", "timeout"}
        ),
        None,
    )
    defense_team_id = next(
        (
            team_id
            for team_id in (game.home_team_id, game.away_team_id)
            if team_id != offense_team_id
        ),
        None,
    )
    return {
        "game_id": game.id,
        "date": str(game.game_date),
        "home_team_id": game.home_team_id,
        "away_team_id": game.away_team_id,
        "season": game.season,
        "season_type": game.season_type,
        "data_status": game.data_status,
        "possession_index": possession_index,
        "sequence_id": f"game:{game.id}:poss:{possession_index}",
        "previous_sequence_id": None,
        "next_sequence_id": None,
        "unit_type": unit_type,
        "start_period": rows[0]["period"],
        "end_period": rows[-1]["period"],
        "start_clock": rows[0]["clock"],
        "end_clock": rows[-1]["clock"],
        "team_ids": team_ids,
        "player_ids": player_ids,
        "player_names": player_names,
        "row_count": len(rows),
        "score_before": rows[0]["score_before"],
        "score_after": rows[-1]["score_after"],
        "margin_before": rows[0]["score_before"]["home"] - rows[0]["score_before"]["away"],
        "margin_after": rows[-1]["score_after"]["home"] - rows[-1]["score_after"]["away"],
        "offense_team_id": offense_team_id,
        "defense_team_id": defense_team_id,
        "normalized_event_types": sorted({row["event_type"] for row in rows}),
        "possession_result": possession_result,
        "lineup_ids": [],
        "source_name": game.source_name,
        "source_url": game.source_url,
    }


def build_possession_chunks(
    game: Any,
    events: list[Any],
    *,
    contextual_event_windows: bool = True,
) -> list[PossessionChunk]:
    """Build confident possessions, otherwise honestly labeled event windows."""
    ordered = sorted(events, key=lambda event: (event.period, event.sequence, event.id or 0))
    chunks: list[PossessionChunk] = []
    current: list[dict[str, Any]] = []
    current_period: int | None = None
    pending_end = False
    confident_possession = True
    possession_result: str | None = None
    score = (0, 0)

    def flush() -> None:
        nonlocal current, pending_end, confident_possession, possession_result
        if not current:
            return
        unit_type = "possession" if confident_possession and possession_result else "event_window"
        metadata = _metadata(
            game,
            len(chunks),
            current,
            unit_type=unit_type,
            possession_result=possession_result if unit_type == "possession" else None,
        )
        if chunks:
            metadata["previous_sequence_id"] = chunks[-1].chunk_id
            chunks[-1].metadata["next_sequence_id"] = metadata["sequence_id"]
        chunks.append(
            PossessionChunk(
                chunk_id=metadata["sequence_id"],
                game_id=game.id,
                text=_chunk_text(
                    game,
                    current,
                    unit_type=unit_type,
                    possession_result=metadata["possession_result"],
                ),
                metadata=metadata,
                rows=current,
            )
        )
        current = []
        pending_end = False
        confident_possession = True
        possession_result = None

    for event in ordered:
        if current_period is not None and event.period != current_period:
            flush()
        current_period = event.period
        description = str(event.description or "").lower()
        continuation = (
            event.event_type in _CONTINUATION_TYPES
            or (event.event_type == "rebound" and possession_result == "free_throws")
            or any(term in description for term in ("review", "overturn", "technical", "flagrant"))
        )
        if pending_end and not continuation:
            flush()
        row = _event_row(event, score_before=score)
        current.append(row)
        score = row["home_score"], row["away_score"]

        if any(term in description for term in ("review", "overturn", "clear path")):
            confident_possession = False
        if event.event_type in {"made_shot", "turnover"}:
            pending_end = True
            possession_result = event.event_type
        elif event.event_type == "free_throw":
            # Consecutive attempts and and-one continuations remain together.
            pending_end = True
            possession_result = "free_throws"
        elif event.event_type == "rebound" and event.team_id:
            if "offensive" in description:
                pending_end = False
                possession_result = None
            elif "defensive" in description:
                pending_end = True
                possession_result = "defensive_rebound"
            else:
                confident_possession = False
        elif event.event_type == "jump_ball":
            confident_possession = False
            pending_end = "gains possession" in description
        elif event.event_type == "period_end":
            flush()
        if not contextual_event_windows and pending_end:
            flush()

    flush()
    return chunks
