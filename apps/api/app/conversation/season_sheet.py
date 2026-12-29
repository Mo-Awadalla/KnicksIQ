"""Render regular-season evidence for the writer without changing what the checker sees."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

from app.conversation.season_facts import PlayerSeason, SeasonFacts, season_facts
from app.conversation.stat_sheet import Line, Sheet
from app.core.logging import get_logger
from sqlalchemy.exc import SQLAlchemyError

if TYPE_CHECKING:
    from app.conversation.facts import FactDesk

ROTATION = 10
logger = get_logger("knicksiq.conversation")


def _team(facts: SeasonFacts, opening: str) -> Line:
    r, scoring = facts.records, facts.scoring
    line = (
        f"{opening} {r['record']}. "
        f"{r['close_record']} in games decided by five or fewer, "
        f"{r['blowout_record']} in games decided by ten or more, "
        f"{r['home_record']} at home, {r['road_record']} on the road, "
        f"{r['last10_record']} in their last 10. They scored {scoring['points']} points "
        f"a game and allowed {scoring['allowed']}, a margin of {scoring['margin']:+} a game."
    )
    if facts.against_winners:
        line += f" {facts.against_winners} against teams with winning records."
    if not facts.complete:
        line += f" Partial season: {len(facts.games)} games through {facts.games[-1].day}."
    return Line(line, {**scoring, "games": len(facts.games)}, records=r)


def _player(player: PlayerSeason) -> Line:
    m = player.metrics
    shot = ""
    if player.three_attempts:
        shot = f"{m['three_pct']}% from three on {m['threes']} threes a game, "
    if "ts" in m:
        shot += f"{m['ts']}% true shooting, "
    role = "starter" if player.starter else "bench"
    if 0 < player.starts < player.games:
        if player.starter:
            role += f", with {player.games - player.starts} off the bench"
        else:
            role += f", with {player.starts} starts"
    line = (
        f"{shot}{m['points']} points, {m['minutes']} minutes, "
        f"{m['rebounds']} rebounds, {m['assists']} assists, {m['turnovers']} turnovers, "
        f"plus-minus {m['plus_minus']:+} a game in {player.games} games, {role}"
    )
    return Line(line, m, player=player)


def _league(facts: SeasonFacts) -> Line:
    rates = facts.league
    parts = []
    if "three_pct" in rates:
        parts.append(f"{rates['three_pct']}% from three")
    if "ts" in rates:
        parts.append(f"{rates['ts']}% true shooting")
    return Line("League average: " + ", ".join(parts) + "." if parts else "", rates)


def build_sheet(now: SeasonFacts, last: SeasonFacts | None) -> Sheet:
    before = {p.id: _player(p) for p in last.players} if last else {}
    counts = Counter(p.full_name for p in now.players)
    players = {
        p.full_name: (_player(p), before.get(p.id, Line()))
        for p in now.players
        if counts[p.full_name] == 1
    }
    team = _team(now, f"This season ({now.season}) the Knicks are")
    previous = _team(last, "Last season they went") if last else Line()
    return Sheet(
        (team, previous),
        _league(now),
        players,
        tuple(players)[:ROTATION],
        seasons=(now, last) if last else (now,),
    )


async def latest_sheet(desk: FactDesk) -> Sheet | None:
    """Use the same published seasons as the turn's lookups and clutch questions."""
    try:
        async with desk.snapshot() as (db, pinned):
            releases = sorted(pinned, key=lambda r: r.season, reverse=True)
            if not releases:
                return None
            now = await season_facts(db, releases[0])
            if not now.games:
                return None
            last = await season_facts(db, releases[1]) if len(releases) > 1 else None
            return build_sheet(now, last if last and last.games else None)
    except SQLAlchemyError as exc:
        logger.warning("conversation.sheet_unavailable", error_type=type(exc).__name__)
        return None
