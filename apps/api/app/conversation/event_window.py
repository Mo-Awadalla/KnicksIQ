from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict
from typing import TYPE_CHECKING, NamedTuple

from app.conversation.event_selection import event_players, event_request, select_events
from app.models.game import Game
from app.models.game_event import GameEvent
from app.models.report import Report
from app.services.analyst_citations import PLAY_EXAMPLE, requested_sources
from app.services.analyst_dispatch import season_matches
from app.services.analyst_provenance import event_projection, row_receipt
from app.services.archive_clock import moment_from_question
from app.services.evidence_contracts import Evidence, ToolResult
from app.services.verified_runs import verified_runs
from sqlalchemy import select
from sqlalchemy.orm import joinedload

if TYPE_CHECKING:
    from app.services.analyst_tools import AnalystTools

_DURATION = re.compile(
    r"\b(first|opening|last|final|closing)\s+"
    r"(?:(one|two|three|four|five|six|seven|eight|nine|ten|\d{1,2})\s+)?"
    r"(minutes?|mins?|seconds?|secs?)\b",
    re.IGNORECASE,
)
_NUMBERS = {
    word: number
    for number, word in enumerate(
        ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"), 1
    )
}


_NUMBERS_ORDINAL = {"first": 1, "second": 2, "third": 3, "fourth": 4}
_OVERTIME = re.compile(
    r"\b(?:(first|second|third|double|triple|[1-9](?:st|nd|rd|th)?)\s*)?(?:overtime|OT)\b", re.I
)


def _seconds(event: GameEvent) -> float | None:
    clock = re.fullmatch(r"(\d{1,2}):([0-5]\d(?:\.\d+)?)", event.clock)
    if not clock or event.period < 1:
        return None
    seconds = int(clock[1]) * 60 + float(clock[2])
    return seconds if seconds <= (720 if event.period <= 4 else 300) else None


def _period_name(period: int) -> str:
    return f"Q{period}" if period <= 4 else "OT" if period == 5 else f"{period - 4}OT"


def _event_statement(row: dict[str, object], game: Game) -> str:
    period_value = row["period"]
    if not isinstance(period_value, int):
        raise ValueError("Event period must be an integer")
    period_name = _period_name(period_value)
    statement = (
        f"{game.game_date} {game.away_team_id} at {game.home_team_id}: "
        f"{period_name} {row['clock']}: {row['description']}"
    )
    away_score, home_score = row["away_score"], row["home_score"]
    # A recorded 0-0 is ambiguous, so omit that score.
    if (
        isinstance(away_score, int)
        and isinstance(home_score, int)
        and (away_score != 0 or home_score != 0)
    ):
        statement += f" ({game.away_team_id} {away_score}, {game.home_team_id} {home_score})"
    return statement.rstrip(".") + "."


class _Selection(NamedTuple):
    team_id: str
    start_sequence: int
    end_sequence: int


async def report_interval(tools: AnalystTools, question: str) -> str | None:
    """Use only the reviewed selection's boundaries. Recompute scoring from the events."""
    scope = tools.scope
    if (
        not scope
        or not season_matches(tools)
        or not re.search(
            r"\b(?:key|decisive|turning) (?:sequence|stretch|point|moment)\b", question
        )
    ):
        return None
    games = tools.selected_games(scope)
    if len(games) != 1:
        return None
    game = games[0]
    own, allowed = tools.score(game)
    field = Report.worst_stretch if own < allowed else Report.turning_point
    selected = await tools.db.scalar(
        select(field).where(
            Report.release_id == tools.release.id,
            Report.game_id == game.id,
            Report.report_type == "postgame",
            Report.reviewed.is_(True),
        )
    )
    match = re.search(r"\(events (\d+)-(\d+), inclusive\)\.$", selected or "")
    if not match:
        return None
    team = game.home_team_id if game.home_score > game.away_score else game.away_team_id
    pick = _Selection(team, int(match[1]), int(match[2]))
    rows = await tools.db.execute(
        select(
            GameEvent.sequence,
            GameEvent.period,
            GameEvent.clock,
            GameEvent.home_score,
            GameEvent.away_score,
        ).where(GameEvent.game_id == game.id, GameEvent.sequence <= pick.end_sequence)
    )
    verified = verified_runs(game, rows, [pick])
    if not verified:
        return None
    segment = verified[0]
    return (
        f"On {game.game_date}, {team} outscored its opponent "
        f"{segment['points_for']}-{segment['points_against']} from "
        f"Q{segment['period']} {segment['start_clock']} to "
        f"Q{segment['end_period']} {segment['end_clock']}. "
        "That swing doesn't prove what decided the game. Is that the stretch you meant?"
    )


def _capture(tools: AnalystTools, game: Game, event: GameEvent) -> str:
    reference = row_receipt(tools.release.version, "game_events", game.id, event.sequence)
    if tools.provenance.enabled and reference not in tools.provenance.rows:
        tools.provenance.capture_row(
            reference,
            collection="game_events",
            canonical_id=f"event:{game.nba_game_id}:{event.sequence}",
            row=event_projection(game, event),
            source_row_id=event.id,
            sequence_id=event.sequence,
        )
    return reference


async def event_window(tools: AnalystTools) -> ToolResult | None:
    scope = tools.scope
    sources = requested_sources(tools.question)
    if sources and "possessions" not in sources:
        return None
    if scope is None or scope.operation_reason:
        return None
    request = event_request(tools.question)
    if scope.comparison:
        if request:
            return ToolResult(
                status="ambiguous_entity",
                message="Which game should I check? A date would help.",
            )
        return None
    overtime = _OVERTIME.search(tools.question)
    periods = scope.periods
    if overtime and overtime[1]:
        ordinal = overtime[1].lower()
        labels = {"first": 1, "second": 2, "double": 2, "third": 3, "triple": 3}
        periods = [4 + (labels[ordinal] if ordinal in labels else int(ordinal[0]))]
    elif (
        request
        and not periods
        and (
            short := re.search(
                r"\b(?:in|of|during) (?:the )?(first|second|third|fourth|[1-4](?:st|nd|rd|th))\b"
                r"(?! (?:half|overtime|ot|minute|second))",
                tools.question,
                re.I,
            )
        )
    ):
        ordinal = short[1].lower()
        periods = [int(ordinal[0]) if ordinal[0].isdigit() else _NUMBERS_ORDINAL[ordinal]]
    moment = moment_from_question(tools.question, periods or ([5] if overtime else []))
    # A period and clock identify the actual play, not a whole-quarter total
    # or a potentially truncated excerpt from the surrounding possession.
    if scope.operation is not None and not (
        (request and scope.operation in {"period_scoring", "player_metric"})
        or (scope.operation == "period_scoring" and moment is not None)
        or (
            scope.operation == "player_metric"
            and PLAY_EXAMPLE.search(tools.question)
            and not (scope.metric or scope.stat or scope.threshold)
        )
    ):
        return None
    if scope.requires_clarification and not scope.game_ids and not request:
        return None
    if scope.clarification_reason not in (None, "ambiguous_metric"):
        return None
    if scope.clarification_reason == "ambiguous_metric" and re.search(
        r"\b(?:runs?|stretch(?:es)?|deficits?|collapses?|collpase|droughts?)\b",
        tools.question,
        re.IGNORECASE,
    ):
        return None
    duration = _DURATION.search(tools.question)
    half = re.search(r"\b(first|second) half\b", tools.question, re.I)
    regulation = re.search(r"\bregulation\b", tools.question, re.I)
    if re.search(r"\b(?:at|with)\s+\d{1,2}:\d{2}\b", tools.question) and moment is None:
        return ToolResult(
            status="ambiguous_entity",
            message="Which quarter or overtime does that clock refer to?",
            scope={"release": tools.release.version, **scope.model_dump(mode="json")},
        )
    whole_game = (
        duration is None and moment is None and not periods and not regulation and not overtime
    )
    if whole_game and not request and "possessions" not in sources:
        return None
    if not season_matches(tools):
        return ToolResult(
            status="unsupported_metric_or_scope",
            message=f"Available season: {tools.release.season}.",
            scope={"release": tools.release.version, **scope.model_dump(mode="json")},
        )
    games = tools.selected_games(scope)
    if len(games) != 1 or len(scope.team_ids) > 1:
        return ToolResult(
            status="ambiguous_entity" if games else "no_matching_results",
            message="Which game do you mean? A date would help."
            if games
            else "I couldn't find a matching game to check in the play-by-play.",
            choices=[f"{g.game_date}: {g.away_team_id} at {g.home_team_id}" for g in games[:8]],
            scope={"release": tools.release.version, **scope.model_dump(mode="json")},
        )
    game = games[0]
    try:
        events = list(
            (
                await tools.db.execute(
                    select(GameEvent)
                    .options(joinedload(GameEvent.player))
                    .join(Game, Game.id == GameEvent.game_id)
                    .where(Game.id == game.id, Game.release_id == tools.release.id)
                    .order_by(GameEvent.period, GameEvent.sequence, GameEvent.id)
                )
            ).scalars()
        )
    except Exception:
        return ToolResult(
            status="dependency_failure",
            message="Play-by-play for this event window is temporarily unavailable.",
            scope={"release": tools.release.version, **scope.model_dump(mode="json")},
        )
    if regulation:
        periods = [4] if duration else [1, 2, 3, 4]
    elif overtime:
        available = sorted({event.period for event in events if event.period >= 5})
        if not overtime[1]:
            if moment and len(available) > 1:
                return ToolResult(
                    status="ambiguous_entity",
                    message="Which overtime does that clock refer to?",
                )
            periods = [max(available, default=5)] if duration else available or [5]
    elif duration and half:
        first = duration[1].casefold() in {"first", "opening"}
        start = 1 if half[1].casefold() == "first" else 3
        periods = [start if first else start + 1]
    elif whole_game:
        periods = sorted({event.period for event in events})
    elif not periods:
        first = duration is not None and duration[1].casefold() in {"first", "opening"}
        periods = [
            min((event.period for event in events), default=1)
            if first
            else max((event.period for event in events), default=4)
        ]
    bounds: dict[int, tuple[int, int]] = {}
    for period in periods:
        maximum = 720 if period <= 4 else 300
        low, high = 0, maximum
        if duration is not None:
            amount_text = duration[2]
            amount = (
                1
                if amount_text is None
                else int(amount_text)
                if amount_text.isdigit()
                else _NUMBERS[amount_text.casefold()]
            )
            seconds = amount * (60 if duration[3].casefold().startswith("min") else 1)
            if not 0 < seconds <= maximum:
                return ToolResult(
                    status="ambiguous_entity",
                    message="Choose an event interval within the named quarter or overtime.",
                    scope={"release": tools.release.version, **scope.model_dump(mode="json")},
                )
            if duration[1].lower() in {"first", "opening"}:
                low = maximum - seconds
            else:
                high = seconds
        elif moment is not None:
            low = high = moment.seconds_remaining
        bounds[period] = low, high
    eligible = [
        event
        for event in events
        if event.period in bounds
        and (seconds := _seconds(event)) is not None
        and bounds[event.period][0] <= seconds <= bounds[event.period][1]
        and (request or not scope.player_ids or event.player_id in scope.player_ids)
    ]
    count = request is not None and request.order == "count"
    scoreboard = []
    if request:
        players = event_players(tools, scope.player_ids)
        if players != scope.player_ids:
            tools.scope = scope = scope.model_copy(update={"player_ids": players})
        selected = select_events(request, game, events, eligible, players)
        if selected is None or (not selected.plays and not count):
            return ToolResult(
                status="no_matching_results",
                message=f"I couldn't verify that play in the {game.game_date} play-by-play.",
                scope={"release": tools.release.version, **scope.model_dump(mode="json")},
            )
        eligible, scoreboard = selected
    elif whole_game and PLAY_EXAMPLE.search(tools.question):
        example = min(
            (e for e in eligible if e.description),
            key=lambda e: (e.team_id != "NYK", e.event_type != "made_shot"),
            default=None,
        )
        eligible = [example] if example else []
    elif (
        not duration
        and not moment
        and not re.search(
            r"\b(?:timeouts?|substitutions?|jump ball|start|end)\b", tools.question, re.I
        )
    ):
        # Don't spend a short example window on period markers or dead balls.
        admin = {"period_start", "period_end", "timeout", "substitution", "jump_ball"}
        eligible = [event for event in eligible if event.event_type not in admin] or eligible
    rows = []
    source_receipts = []
    for event in eligible:
        description = event.description
        if request and (name := event.player_name) and not name.startswith("NBA Player "):
            if not description:
                description = f"{name} made a " + (
                    "free throw" if event.event_type == "free_throw" else "field goal"
                )
            elif name.split()[-1].lower() not in description.lower():
                description = f"{name}: {description}"
        rows.append(
            {
                "event_id": event.id,
                "game_id": game.id,
                "sequence": event.sequence,
                "period": event.period,
                "clock": event.clock,
                "team_id": event.team_id,
                "player_id": event.player_id,
                "event_type": event.event_type,
                "description": description,
                "home_score": event.home_score,
                "away_score": event.away_score,
            }
        )
        if count:
            continue
        reference = _capture(tools, game, event)
        statement = _event_statement(rows[-1], game)
        source_receipts.append(
            Evidence(
                evidence_id=reference,
                release_id=tools.release.version,
                game_id=game.id,
                text=statement,
                source_name=game.source_name,
                source_url=game.source_url,
                metadata={
                    "document_collection": "possessions",
                    "event_sequence": event.sequence,
                    "player_id": event.player_id,
                    "period": event.period,
                    "clock": event.clock,
                },
            )
        )
    window = {
        "periods": periods,
        "seconds_remaining": {
            str(period): {"min": low, "max": high} for period, (low, high) in bounds.items()
        },
        "selection": (
            "first"
            if duration and duration[1].casefold() in {"first", "opening"}
            else "last"
            if duration
            else "exact"
            if moment
            else "all"
        ),
    }
    if request:
        window["event"] = asdict(request)
    if not rows and not count:
        return ToolResult(
            status="no_matching_results",
            message="No play-by-play rows are available for that archived event window; "
            "this does not establish that nothing happened.",
            scope={
                "release": tools.release.version,
                **scope.model_dump(mode="json"),
                "event_window": window,
            },
        )
    statements = []
    for source in source_receipts:
        if sum(map(len, statements)) + len(source.text) > 4500:
            statements.append("Further matching events are retained in the private record.")
            break
        statements.append(source.text)
    text = " ".join(statements)
    if count:
        label = "" if scope.periods or whole_game else ", " + ", ".join(map(_period_name, periods))
        text = (
            f"{game.game_date} {game.away_team_id} at {game.home_team_id}{label}: "
            f"{len(rows)} lead change{'s' if len(rows) != 1 else ''}."
        )
    sources_used = (
        [_capture(tools, game, event) for event in scoreboard]
        if scoreboard
        else [item.evidence_id for item in source_receipts]
    )
    digest = hashlib.sha256(
        json.dumps(
            [tools.release.version, game.id, window, rows, sources_used], sort_keys=True
        ).encode()
    ).hexdigest()
    receipt = Evidence(
        evidence_id=f"{tools.release.version}:event-window:{digest}",
        release_id=tools.release.version,
        game_id=game.id,
        text=text,
        source_name=game.source_name,
        source_url=game.source_url,
        metadata={
            "document_collection": "game_events" if count else "possessions",
            "data_version": tools.release.version,
            "game_id": game.id,
            "event_window": window,
            "rows": rows,
            "source_evidence_ids": sources_used,
        },
    )
    claim = tools.claim(
        subject="team:NYK",
        metric="lead_changes" if count else "event_window",
        value=len(rows) if count else {"rows": rows},
        unit="lead changes" if count else "recorded events",
        games=[game],
        scope=scope,
        statement=text,
        denominator=None,
        evidence=[receipt],
        sample=len(sources_used) if count else len(rows),
        window=window,
        operation="event_window",
        considered_game_ids=[game.id],
        filters={"event_window": window},
        limitations=["Recorded events in this interval only; no causal inference."],
        population="recorded events in the selected game interval",
    )
    return ToolResult(
        status="ok",
        message="Scoped play-by-play receipts.",
        claims=[claim],
        evidence=[receipt] if count else [receipt, *source_receipts],
        scope={
            "release": tools.release.version,
            **scope.model_dump(mode="json"),
            "event_window": window,
        },
    )
