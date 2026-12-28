"""Private factual workflows against the comparison archive."""

from app.core.db import AsyncSessionLocal
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.models.game_event import GameEvent
from app.services.analyst_tools import AnalystTools
from app.tests.support.analyst_archive import OPENING_GAMES, active_release, add_game
from app.tests.support.factual_queries import lookup
from sqlalchemy import select

ARCHIVE = (
    *OPENING_GAMES,
    ("2026-01-03", "NYK", "PHI", 119, 130),
    ("2026-01-05", "DET", "NYK", 121, 90),
    ("2026-01-07", "NYK", "LAC", 123, 111),
    ("2026-01-14", "SAC", "NYK", 112, 101),
    ("2026-01-15", "GSW", "NYK", 126, 113),
    ("2026-01-17", "NYK", "PHX", 99, 106),
    ("2026-01-19", "NYK", "DAL", 97, 114),
    ("2026-01-21", "NYK", "BKN", 120, 66),
    ("2026-02-06", "DET", "NYK", 118, 80),
)

# Observed (home_score - away_score) values for the games with play-by-play margins.
MARGINS = {
    "2025-12-31": (4, -2),
    "2026-01-21": (0, 20, 30),
    "2026-02-06": (38, 20, 3),
}


async def seed_operations_archive(db_session) -> DatasetRelease:
    release = await active_release(db_session, "analyst-operations-test", "c" * 64)
    for index, fixture in enumerate(ARCHIVE):
        day, _, _, home_score, away_score = fixture
        game = await add_game(
            db_session,
            release,
            f"operations-{index}",
            (*fixture, "regular"),
            data_status="analysis_ready" if day in MARGINS else "summary_only",
        )
        for sequence, margin in enumerate(MARGINS.get(day, ()), start=1):
            db_session.add(
                GameEvent(
                    game_id=game.id,
                    sequence=sequence,
                    period=1,
                    clock="12:00",
                    event_type="made_shot",
                    description="",
                    home_score=home_score,
                    away_score=away_score - margin,
                    score_margin=margin,
                )
            )
    await db_session.commit()
    return release


async def _archive_index(db, release):
    games = (await db.execute(select(Game).where(Game.release_id == release.id))).scalars()
    return release.version, {game.game_date.isoformat(): game.id for game in games}


async def operations_archive(db):
    return await _archive_index(db, await seed_operations_archive(db))


async def comparison_archive(db):
    from app.tests.test_analyst_comparisons import _seed_archive

    return await _archive_index(db, await _seed_archive(db))


async def scope_archive(db):
    from app.tests.test_analyst_scope_composition import _seed_archive

    return await _archive_index(db, await _seed_archive(db))


async def player_archive(db):
    from app.tests.support.player_archive import _seed_release_stats

    release, _ = await _seed_release_stats(db)
    return await _archive_index(db, release)


def game_ids(tools: AnalystTools, *days: str) -> list[int]:
    wanted = set(days)
    return sorted(game.id for game in tools.games if game.game_date.isoformat() in wanted)


async def prepare_tools(db, release, question, state=None) -> AnalystTools:
    tools = AnalystTools(db, release, question, release.season, state or {})
    await tools.prepare()
    return tools


async def run_lookup(db, release, question, state=None):
    tools = await prepare_tools(db, release, question, state)
    return tools, await lookup(tools)


async def query_in_release(question, version, state=None):
    from app.conversation.facts import PERSISTED_STATE_KEYS

    async with AsyncSessionLocal() as db:
        release = (
            await db.execute(
                select(DatasetRelease).where(
                    DatasetRelease.version == version,
                    DatasetRelease.status == "active",
                    DatasetRelease.validation_passed.is_(True),
                )
            )
        ).scalar_one()
        tools, result = await run_lookup(db, release, question, state)
        persisted = {key: tools.state[key] for key in PERSISTED_STATE_KEYS if key in tools.state}
        return result, persisted


async def ask(question, version):
    result, _ = await query_in_release(question, version)
    return result


def delivered_claims(result):
    return [claim.model_dump(mode="json") for claim in result.claims]


def claims(result):
    delivered = delivered_claims(result)
    metrics = [claim["metric_id"] for claim in delivered]
    assert len(metrics) == len(set(metrics)), metrics
    return {claim["metric_id"]: claim for claim in delivered}


def grouped(result, metric):
    delivered = [claim for claim in delivered_claims(result) if claim["metric_id"] == metric]
    groups = [claim["eligibility"]["comparison_group"] for claim in delivered]
    assert len(groups) == len(set(groups)), groups
    return dict(zip(groups, delivered, strict=True))
