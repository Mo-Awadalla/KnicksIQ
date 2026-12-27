from __future__ import annotations

import re
from datetime import date

from app.models.game import Game
from app.tests.support.chat_client import public_only, runtime, settled, state
from app.tests.support.player_archive import scalar_turn, towns_stats

__all__ = ["runtime"]


async def test_one_observed_appearance_does_not_make_the_considered_scope_one_game(runtime):
    async with towns_stats(runtime) as (session, query):
        games = query.where(
            Game.game_date >= date(2026, 1, 1),
            Game.game_date <= date(2026, 1, 3),
            (Game.home_team_id == "BOS") | (Game.away_team_id == "BOS"),
        ).order_by(Game.game_date)
        rows = (await session.execute(games)).scalars().all()
        assert len(rows) == 3
        for row in rows[1:]:
            row.minutes = 0
    question = (
        "What do you think of Karl-Anthony Towns's average points against Boston in January 2026?"
    )
    updates, persisted = await scalar_turn(
        runtime, question, "Towns had 16 points in that one. [[f1]]", "[[f1]]"
    )
    public_only(updates)
    reply = persisted["exchanges"][0]["reply"]
    assert reply["status"] == "complete"
    assert re.search(r"\b16(?:\.0)? points\b", reply["text"])
    assert "per appearance" in reply["text"]
    assert "2026-01-01" in reply["text"]
    assert "in that one" not in reply["text"]
    assert settled(updates) == persisted
    assert len((await state(runtime))["requests"]) == 2
