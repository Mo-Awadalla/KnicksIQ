"""Release and schedule setup shared by analyst integration tests."""

from datetime import UTC, date, datetime

from app.models.box_score import PeriodScore, PlayerGameStat, TeamGameStat
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.models.player import Player
from sqlalchemy import select

OPENING_GAMES = (
    ("2025-11-05", "NYK", "BOS", 112, 104),
    ("2025-11-20", "BOS", "NYK", 100, 108),
    ("2025-12-05", "NYK", "BOS", 118, 110),
    ("2025-12-15", "BOS", "NYK", 120, 99),
    ("2025-12-31", "SAS", "NYK", 134, 132),
    ("2026-01-02", "NYK", "ATL", 99, 111),
)


async def active_release(db_session, version: str, manifest_sha256: str) -> DatasetRelease:
    release = DatasetRelease(
        version=version,
        season="2025-26",
        source="test",
        manifest_sha256=manifest_sha256,
        validation_passed=True,
        status="active",
        activated_at=datetime.now(UTC),
    )
    db_session.add(release)
    await db_session.flush()
    return release


async def numbered_release(db_session, prefix: str, number: int):
    release = await active_release(db_session, f"{prefix}-{number}", f"{number:064x}")
    players = {
        player.full_name: player for player in (await db_session.execute(select(Player))).scalars()
    }
    return release, players


async def add_game(db_session, release, game_id: str, fixture, *, data_status="analysis_ready"):
    day, home, away, home_score, away_score, season_type = fixture
    game = Game(
        release_id=release.id,
        nba_game_id=game_id,
        season=release.season,
        game_date=date.fromisoformat(day),
        home_team_id=home,
        away_team_id=away,
        home_score=home_score,
        away_score=away_score,
        status="final",
        season_type=season_type,
        data_status=data_status,
        source_name="test",
        source_game_id=game_id,
    )
    db_session.add(game)
    await db_session.flush()
    return game


async def add_schedule(db_session, release, prefix: str, archive) -> list[Game]:
    return [
        await add_game(db_session, release, f"{prefix}-{index}", fixture)
        for index, fixture in enumerate(archive)
    ]


async def seed_metrics(
    db_session,
    games: list[tuple[str, str, str, int, int]],
    *,
    box: dict[str, list[tuple[int, int, int, int, int]]] | None = None,
    team: list[tuple[int, int, int, int, int, int]] | None = None,
    periods: dict[int, list[int]] | None = None,
) -> DatasetRelease:
    """Seed one schedule with optional player, team and quarter box scores.

    Player rows: minutes, points, assists, 3PM, 3PA. Team: FGM, FGA, 3PM, 3PA, points, turnovers.
    """
    release, players = await numbered_release(db_session, "metric-authority-test", 1)
    for index, fixture in enumerate(games):
        game = await add_game(db_session, release, f"authority-{index}", (*fixture, "regular"))
        for name, rows in (box or {}).items():
            minutes, points, assists, made, attempted = rows[index]
            db_session.add(
                PlayerGameStat(
                    release_id=release.id,
                    game_id=game.id,
                    player_id=players[name].id,
                    team_id="NYK",
                    starter=True,
                    minutes=minutes,
                    points=points,
                    assists=assists,
                    three_pointers_made=made,
                    three_pointers_attempted=attempted,
                )
            )
        if team is not None:
            fgm, fga, tpm, tpa, points, turnovers = team[index]
            db_session.add(
                TeamGameStat(
                    release_id=release.id,
                    game_id=game.id,
                    team_id="NYK",
                    points=points,
                    field_goals_made=fgm,
                    field_goals_attempted=fga,
                    three_pointers_made=tpm,
                    three_pointers_attempted=tpa,
                    turnovers=turnovers,
                )
            )
        for period, series in (periods or {}).items():
            db_session.add(
                PeriodScore(
                    release_id=release.id,
                    game_id=game.id,
                    team_id="NYK",
                    period=period,
                    points=series[index],
                )
            )
    await db_session.commit()
    return release
