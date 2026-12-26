"""Deterministic player identity resolution from the question text alone.

Curated aliases and full names are authoritative and consume their spans before any
ambiguous surname or fuzzy match, so a shared surname never silently picks a player.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from app.models.box_score import PlayerGameStat
from app.models.player import Player
from app.services.player_identity import player_aliases, player_ids
from app.services.query_operations import normalize_text
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

_NAME_STOPWORDS = {
    "against",
    "average",
    "before",
    "break",
    "compare",
    "game",
    "games",
    "home",
    "knicks",
    "last",
    "losses",
    "month",
    "points",
    "previous",
    "road",
    "season",
    "since",
    "the",
    "this",
    "wins",
    "well",
}


def name_candidates(question: str) -> list[str]:
    candidates: list[str] = []
    for raw in re.findall(r"\b[A-Za-z][A-Za-z'-]{2,}(?:\s+[A-Za-z][A-Za-z'-]{2,})?\b", question):
        normalized = normalize_text(raw)
        words = normalized.split()
        if words and not all(word in _NAME_STOPWORDS for word in words):
            candidates.append(normalized)
            if len(words) == 2:
                candidates.extend(word for word in words if word not in _NAME_STOPWORDS)
    return list(dict.fromkeys(candidates))


def resolve_player_mentions(
    question: str,
    players: list[Player],
    *,
    typo_threshold: float,
    allow_fuzzy: bool = True,
    knicks: set[int] | None = None,
) -> tuple[list[int], list[str]]:
    resolved, ambiguous = player_ids(
        ((p.id, p.full_name) for p in players), question, knicks=knicks
    )
    if resolved or ambiguous or not allow_fuzzy:
        return resolved, ambiguous

    aliases = [(p, player_aliases(p.full_name)) for p in players]
    for candidate in name_candidates(question):
        scores = [
            (max(SequenceMatcher(None, candidate, alias).ratio() for alias in variants), player)
            for player, variants in aliases
        ]
        best = max((score for score, _ in scores), default=0)
        if best < typo_threshold:
            continue
        close = [player for score, player in scores if best - score < 0.06]
        if len(close) == 1:
            return [close[0].id], []
        return [], sorted(player.full_name for player in close)
    return [], []


async def resolve_release_players(
    db: AsyncSession, release_id: int | None, question: str, typo_threshold: float
) -> tuple[list[int], list[str]]:
    """Use box score affiliations, not a player's current team, for archived games."""
    if release_id is None:
        players = list(await db.scalars(select(Player).order_by(Player.full_name)))
        knicks = {p.id for p in players if p.team_id == "NYK"}
    else:
        rows = await db.execute(
            select(Player, func.count().filter(PlayerGameStat.team_id == "NYK"))
            .join(PlayerGameStat, PlayerGameStat.player_id == Player.id)
            .where(PlayerGameStat.release_id == release_id)
            .group_by(Player.id)
            .order_by(Player.full_name)
        )
        players, knicks = [], set()
        for player, appearances in rows:
            players.append(player)
            if appearances:
                knicks.add(player.id)

    postgres = bool(db.bind and db.bind.dialect.name == "postgresql")
    resolved, ambiguous = resolve_player_mentions(
        question, players, typo_threshold=typo_threshold, allow_fuzzy=not postgres, knicks=knicks
    )
    if resolved or ambiguous or not postgres:
        return resolved, ambiguous

    eligible = {p.id for p in players}
    proposed: dict[int, Player] = {}
    for candidate in name_candidates(question):
        similarity = func.word_similarity(candidate, func.lower(Player.full_name))
        proposal = (
            select(Player)
            .where(Player.id.in_(eligible), similarity >= 0.3)
            .order_by(similarity.desc(), Player.id)
            .limit(5)
        )
        for player in await db.scalars(proposal):
            proposed[player.id] = player
    if not proposed:
        return [], []
    return resolve_player_mentions(question, list(proposed.values()), typo_threshold=typo_threshold)
