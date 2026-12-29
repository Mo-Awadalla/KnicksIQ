"""Comparable coverage of completed Knicks games, independent of source order."""

import hashlib
from collections.abc import Collection


def archive_coverage(season: str, through: str | None, game_ids: Collection[str]) -> dict:
    """Both feeds supply unique NBA game IDs, including their leading zeros."""
    canonical = "\n".join(sorted(game_ids))
    return {
        "season": season,
        "through": through,
        "games": len(game_ids),
        "game_ids_sha256": hashlib.sha256(canonical.encode()).hexdigest(),
    }
