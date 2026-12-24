"""Team judgments must argue from the checked season, not from a roster list."""

import httpx
from app.tests.support.chat_client import plan, runtime, state, text_call, token
from app.tests.test_chat_fan_journeys import exchange, seed
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

__all__ = ["runtime"]


async def expected(url):
    engine = create_async_engine(url)
    try:
        async with engine.connect() as db:
            team = (
                await db.execute(
                    text(
                        """
                        WITH g AS (
                          SELECT CASE WHEN home_team_id='NYK' THEN home_score
                                      ELSE away_score END AS us,
                                 CASE WHEN home_team_id='NYK' THEN away_score
                                      ELSE home_score END AS them
                          FROM games g JOIN dataset_releases d ON d.id=g.release_id
                          WHERE d.status='active' AND g.status='final'
                            AND g.season_type='regular')
                        SELECT sum((us>them)::int), sum((us<them)::int),
                               round(avg(us),1), round(avg(them),1) FROM g
                        """
                    )
                )
            ).one()
            players = (
                await db.execute(
                    text(
                        """
                        SELECT p.full_name FROM player_game_stats s
                        JOIN players p ON p.id=s.player_id
                        JOIN games g ON g.id=s.game_id
                        JOIN dataset_releases d ON d.id=g.release_id
                        WHERE d.status='active' AND g.status='final'
                          AND g.season_type='regular' AND s.team_id='NYK' AND s.minutes>0
                        GROUP BY p.full_name ORDER BY sum(s.minutes) DESC LIMIT 2
                        """
                    )
                )
            ).all()
        return team, [row[0] for row in players]
    finally:
        await engine.dispose()


async def test_team_judgments_use_the_checked_season_and_name_players(runtime):
    await seed(runtime)
    (wins, losses, scored, allowed), leaders = await expected(runtime.url)
    assert wins > losses
    record = f"{wins}-{losses}, above .500,"
    await plan(
        runtime,
        [
            text_call("[[f1]] That isn't a contender yet. They keep losing the close ones."),
            text_call("[[f2]] Closing games is the problem, not the scoring."),
            text_call(f"{leaders[1]} has to give more on both ends."),
        ],
    )
    async with httpx.AsyncClient(
        base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}
    ) as client:
        headers = token()
        first, rev = await exchange(client, headers, "Are we contenders this season?", 0)
        second, rev = await exchange(
            client, headers, "hmm what do you supposed went wrong this season so far", rev
        )
        third, _ = await exchange(client, headers, "who is the weak link then", rev)

    assert record in first and "contender" in first
    assert f"{scored}" in second and f"{allowed}" in second
    assert leaders[1] in third

    requests = (await state(runtime))["requests"]
    assert len(requests) == 3
    for request in requests:
        briefing = "\n".join(m["content"] for m in request["messages"] if m["role"] == "system")
        assert record in briefing
        assert all(name in briefing for name in leaders)
        assert "lookup" not in str(request.get("tools") or "")
