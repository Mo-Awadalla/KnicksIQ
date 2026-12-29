"""The league can advance while the Knicks have an off day."""

import hashlib
from pathlib import Path

from tools.radar.source import STATS, coverage


def test_coverage_tracks_only_knicks_finals(tmp_path: Path) -> None:
    (tmp_path / "PlayerStatistics.csv").write_text(
        ",".join(("gameId", "numMinutes", "points", *STATS.values())) + "\n"
    )
    rows = [
        dict(
            game_id=game_id,
            game_date=day,
            entity_type="team",
            team_id=team,
            entity_id=team,
            points=100,
            phase="regular",
        )
        for game_id, day, teams in (
            ("0022500026", "2025-10-26", ("BOS", "MIA")),
            ("0022500025", "2025-10-25", ("NYK", "MIA")),
            ("0022500003", "2025-10-22", ("NYK", "BOS")),
            ("0022500024", "2025-10-24", ("BOS", "NYK")),
        )
        for team in teams
    ]
    report = coverage(tmp_path, "2025-26", rows, [])
    assert report["dates"] == ["2025-10-22", "2025-10-26"]
    assert report["archive"] == {
        "season": "2025-26",
        "through": "2025-10-25",
        "games": 3,
        "game_ids_sha256": hashlib.sha256(b"0022500003\n0022500024\n0022500025").hexdigest(),
    }
    assert coverage(tmp_path, "2025-26", rows[:2], [])["archive"] == {
        "season": "2025-26",
        "through": None,
        "games": 0,
        "game_ids_sha256": hashlib.sha256(b"").hexdigest(),
    }
