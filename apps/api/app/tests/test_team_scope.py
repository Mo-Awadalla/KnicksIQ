"""Scoring extremes select by Knicks points, not combined score or victory margin."""

from app.tests.support.analytics_workflows import ask, claims, operations_archive


async def test_lowest_scoring_game(client, monkeypatch):
    version, ids = await operations_archive(monkeypatch)
    result = await ask(client, "What was the Knicks lowest-scoring game?", version)
    lowest = claims(result)["points"]
    assert lowest["value"] == 80
    assert lowest["game_ids"] == [ids["2026-02-06"]]
