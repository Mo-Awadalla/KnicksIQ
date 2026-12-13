from __future__ import annotations

from decimal import Decimal, InvalidOperation

from app.conversation.fact_text import fact_statement
from app.conversation.publication import PublishedClaim
from app.services.analyst_player_stats import METRICS
from app.services.analyst_tools import AnalystTools
from app.services.evidence_contracts import VerifiedClaim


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
