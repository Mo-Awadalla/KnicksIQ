"""Select archive receipts from the source types the fan requested."""

from __future__ import annotations

import re

from app.services.evidence_contracts import Evidence

PLAY_EXAMPLE = re.compile(
    r"\b(?:(?:an?|one) (?:actual |real |specific |example )?|(?:actual|real|specific) )"
    r"play\b(?![- ]by[- ]play)",
    re.I,
)
_REQUESTS = (
    ("possessions", re.compile(r"\bplay[- ]?by[- ]?play\b|\bpossessions?\b", re.IGNORECASE)),
    ("possessions", PLAY_EXAMPLE),
    ("reports", re.compile(r"\b(?:game |written )?reports?\b|\brecaps?\b", re.IGNORECASE)),
)


def collection(item: Evidence) -> str | None:
    return item.metadata.get("document_collection")


def requested_sources(question: str) -> frozenset[str]:
    """Source collections the question explicitly asks to see; any one of them satisfies it."""
    return frozenset(name for name, pattern in _REQUESTS if pattern.search(question))


def priority(question: str, evidence: list[Evidence]) -> list[Evidence]:
    """Highest-ranked receipt of each requested source type, in retrieval order."""
    wanted = requested_sources(question)
    first: dict[str, Evidence] = {}
    for item in evidence:
        source = collection(item)
        if source in wanted and source not in first:
            first[source] = item
    return list(first.values())
