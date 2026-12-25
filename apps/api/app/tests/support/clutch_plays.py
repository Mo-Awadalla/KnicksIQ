"""Play-by-play for the two seasons in `two_seasons`, with clutch totals worked out by hand.

2026-27: 1-7. Knicks 18 of 32 and 1 of 2 at the line, 48 points. Opponents 17 of 17 and 28 of 28,
78 points. Brunson 10 of 24. Shamet 7 of 7. Two games can't be used.
2025-26: 6-2. Knicks 16 of 20 and 24 of 24, 70 points. Opponents 16 of 28 and 8 of 8, 50 points.
Brunson 14 of 18.
"""

from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.models.game_event import GameEvent
from app.models.player import Player
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

BRUNSON, HART, SHAMET = "Jalen Brunson", "Josh Hart", "Landry Shamet"


def _decided_late(winner, home, away):
    """Won by three. The winner makes both threes and four free throws; the loser goes 2 of 4."""
    knicks_won = winner == "NYK"
    loser = "BOS" if knicks_won else "NYK"
    star, other = (BRUNSON, None) if knicks_won else (None, BRUNSON)
    closer = None if knicks_won else SHAMET
    score = {winner: (home if knicks_won else away) - 10, loser: (away if knicks_won else home) - 5}

    def play(period, clock, team, who, points, text=None):
        score[team] += points
        kind = "free_throw" if points == 1 else "made_shot" if points else "missed_shot"
        shot = {1: "ft", 2: "2pt", 3: "3pt", 0: "unknown"}[points]
        # A play without points has no score on it, as in last season's data.
        shown = (score["NYK"], score["BOS"]) if points else (0, 0)
        return period, clock, team, who, kind, shot, text or "Play", *shown

    score[loser] -= 2
    return [
        play(4, "7:00", loser, other, 2),  # too early to count
        play(4, "4:30", loser, other, 0),
        play(4, "4:00", winner, star, 3),
        play(4, "3:00", loser, other, 3),
        play(4, "2:00", winner, star, 3),
        play(4, "1:00", loser, other, 0),
        play(4, "0:40", winner, star, 1),
        play(4, "0:40", winner, star, 1),
        play(4, "0:20", loser, closer, 2),
        play(4, "0:05.5", winner, star, 1),
        play(4, "0:05.5", winner, star, 1),
    ]


# The lead passes five at 4:20, so the next two plays don't count. The first free throw is a miss
# that the data labels as made. The last two threes come in overtime.
_IN_AND_OUT = [
    (3, "0:30", "BOS", None, "made_shot", "2pt", "Play", 100, 100),
    (4, "4:50", "NYK", BRUNSON, "made_shot", "3pt", "Play", 103, 100),
    (4, "4:20", "NYK", HART, "made_shot", "3pt", "Play", 106, 100),
    (4, "3:30", "NYK", BRUNSON, "missed_shot", "unknown", "Play", 0, 0),
    (4, "3:00", "BOS", None, "made_shot", "2pt", "Play", 106, 102),
    (4, "2:30", "NYK", HART, "free_throw", "ft", "MISS Hart Free Throw 1 of 2", 0, 0),
    (4, "2:30", "NYK", HART, "free_throw", "ft", "Hart Free Throw 2 of 2", 107, 102),
    (4, "2:00", "BOS", None, "made_shot", "3pt", "Play", 107, 105),
    (4, "1:00", "BOS", None, "made_shot", "3pt", "Play", 107, 108),
    (4, "0:10", "BOS", None, "made_shot", "2pt", "Play", 107, 110),
    (5, "4:00", "NYK", BRUNSON, "made_shot", "3pt", "Play", 110, 110),
    (5, "0:05", "NYK", BRUNSON, "made_shot", "3pt", "Play", 113, 110),
]


def _plays(index, this_season, home, away):
    if this_season and index == 18:
        return []
    if this_season and index == 19:
        home += 1  # the plays disagree with the final score
    if abs(home - away) != 3:
        return [(4, "6:00", "NYK", BRUNSON, "made_shot", "2pt", "Play", home, away)]
    if this_season and home > away:
        return _IN_AND_OUT
    return _decided_late("NYK" if home > away else "BOS", home, away)


async def clutch_plays(url):
    engine = create_async_engine(url)
    try:
        async with async_sessionmaker(engine)() as db, db.begin():
            ids = dict((await db.execute(select(Player.full_name, Player.id))).tuples().all())
            games = await db.execute(
                select(Game, DatasetRelease.status)
                .join(DatasetRelease, DatasetRelease.id == Game.release_id)
                .where(Game.nba_game_id.like("talk-%"))
            )
            for game, status in games.tuples():
                index = int(game.nba_game_id.rpartition("-")[2])
                rows = _plays(index, status == "active", game.home_score, game.away_score)
                for sequence, row in enumerate(rows):
                    period, clock, team, who, kind, shot, text, home, away = row
                    made = None if kind == "missed_shot" else "made"
                    db.add(
                        GameEvent(
                            game_id=game.id,
                            sequence=sequence,
                            period=period,
                            clock=clock,
                            team_id=team,
                            player_id=ids.get(who),
                            event_type=kind,
                            shot_type=shot,
                            shot_result=made or "missed",
                            description=text,
                            home_score=home,
                            away_score=away,
                        )
                    )
    finally:
        await engine.dispose()
