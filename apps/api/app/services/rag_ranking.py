"""Lexical scoring for play-by-play retrieval."""

from __future__ import annotations

import json
import re

from app.services.possession_chunks import PossessionChunk

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def lexical_rank_chunks(
    query: str, chunks: list[PossessionChunk]
) -> list[tuple[PossessionChunk, float]]:
    terms = {token for token in _TOKEN_RE.findall(query.lower()) if len(token) > 2}
    ranked = []
    for chunk in chunks:
        score = 0.0
        if terms:
            text = f"{chunk.text} {json.dumps(chunk.metadata)}"
            tokens = _TOKEN_RE.findall(text.lower())
            counts = (tokens.count(term) for term in terms)
            score = sum(count / (1.2 + count) for count in counts)
            if not score:
                continue
        ranked.append((chunk, score))
    ranked.sort(key=lambda item: (-item[1], item[0].chunk_id))
    return ranked
