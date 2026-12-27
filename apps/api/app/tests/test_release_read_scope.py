"""The factual lookup must exclude games outside the selected release."""

from app.models.game import Game
from app.tests.support.analyst_archive import active_release
from app.tests.support.analytics_workflows import prepare_tools
from sqlalchemy import update


async def test_lookup_excludes_historical_games(db_session):
    release = await active_release(db_session, "read-scope", "b" * 64)
    await db_session.execute(update(Game).where(Game.id == 1).values(release_id=release.id))
    await db_session.commit()
    tools = await prepare_tools(db_session, release, "What was the Knicks record?")
    assert [game.id for game in tools.games] == [1]
