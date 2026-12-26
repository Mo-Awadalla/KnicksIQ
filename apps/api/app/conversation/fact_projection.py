from __future__ import annotations

from decimal import Decimal, InvalidOperation

from app.conversation.fact_text import bounded, fact_statement
from app.conversation.publication import PublishedClaim
from app.services.analyst_citations import collection, priority
from app.services.analyst_player_stats import METRICS
from app.services.analyst_tools import AnalystTools
from app.services.evidence_contracts import Evidence, ToolResult, VerifiedClaim

MAX_FACTS_PER_LOOKUP = 8
MAX_NARRATIVE_FACTS = 3
MAX_NARRATIVE_CHARS = 280


def game_entities(tools: AnalystTools, game_ids: frozenset[int]) -> frozenset[str]:
    return frozenset(
        f"team:{team}"
        for game in tools.games
        if game.id in game_ids
        for team in (game.away_team_id, game.home_team_id)
    )


def project(tools: AnalystTools, claim: VerifiedClaim) -> PublishedClaim:
    game_ids = frozenset(claim.game_ids or ())
    metric, separator, aggregation = claim.metric_id.partition(":")
    one_game_average = (
        aggregation == "average"
        and len(game_ids) == 1
        and claim.sample_size == claim.denominator == 1
        and tools.scope is not None
        and {game.id for game in tools.considered_games(tools.scope)} == game_ids
    )
    value = None
    if (
        claim.subject_id is not None
        and claim.subject_id.startswith("player:")
        and len(game_ids) == 1
        and separator
        and (aggregation in {"game", "total"} or one_game_average)
        and metric in METRICS
        and not any(
            value
            for key, value in claim.filters.items()
            if key not in {"opponent_id", "home_away", "game_result"}
        )
        and isinstance(claim.value, (int, float, str))
        and not isinstance(claim.value, bool)
    ):
        try:
            candidate = Decimal(str(claim.value))
            if candidate.is_finite():
                value = candidate
        except InvalidOperation:
            pass
    return PublishedClaim(
        authority=claim.claim_id,
        text=fact_statement(tools, claim),
        subject=claim.subject_id,
        value=value,
        metric=metric if value is not None else None,
        game_ids=game_ids,
        game_entities=game_entities(tools, game_ids),
    )


def _evidence_claim(tools: AnalystTools, item: Evidence, event: bool) -> PublishedClaim:
    ids = frozenset({item.game_id}) if item.game_id is not None else frozenset()
    player = item.metadata.get("player_id")
    text = item.text
    if not event:
        game = next((g for g in tools.games if g.id == item.game_id), None)
        where = (
            f"the {game.game_date} {game.away_team_id} at {game.home_team_id} game"
            if game
            else f"the {tools.release.season} season"
        )
        text = f"From {where}: {bounded(text, MAX_NARRATIVE_CHARS)}"
    return PublishedClaim(
        authority=item.evidence_id,
        text=text,
        subject=f"player:{player}" if isinstance(player, int) else None,
        game_ids=ids,
        game_entities=game_entities(tools, ids),
    )


def project_result(
    tools: AnalystTools, result: ToolResult, grouped: PublishedClaim | None
) -> tuple[list[PublishedClaim], str, bool]:
    events = any(claim.metric_id == "event_window" for claim in result.claims)
    numeric = (
        [grouped]
        if grouped
        else [project(tools, claim) for claim in result.claims if claim.metric_id != "event_window"]
    )
    narrative = [
        item
        for item in result.evidence
        if collection(item) in {"reports", "possessions"}
        and (not events or isinstance(item.metadata.get("event_sequence"), int))
    ]
    note = ""
    if events:
        total = len(narrative)
        complete = [item for item in narrative if len(item.text) <= MAX_NARRATIVE_CHARS]
        if result.scope.get("event_window", {}).get("selection") == "last":
            narrative = complete[-MAX_NARRATIVE_FACTS:]
            direction = "final"
        else:
            narrative = complete[:MAX_NARRATIVE_FACTS]
            direction = "first"
        if total > len(narrative):
            note = (
                f"Only the {direction} {len(narrative)} complete plays are checked; "
                f"{total - len(narrative)} other matching events are not shown."
            )
        if not narrative and total:
            note = "The matching play is too long to include as one complete checked event."
        reserved_count = len(narrative)
    else:
        reserved = priority(tools.question, narrative)
        narrative = (reserved + [item for item in narrative if item not in reserved])[
            :MAX_NARRATIVE_FACTS
        ]
        reserved_count = len(reserved)
    descriptions = [_evidence_claim(tools, item, events) for item in narrative]
    slots = MAX_FACTS_PER_LOOKUP - len(descriptions)
    statements = descriptions[:reserved_count] + numeric[:slots] + descriptions[reserved_count:]
    return statements, note, events and not narrative
