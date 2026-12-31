"""The players and teams a fan named, checked against the plan made for him."""

from __future__ import annotations

import re

from app.services.player_identity import NICKNAMES, mentions
from app.services.team_aliases import team_ids_in_text
from app.stats.archive import Archive
from app.stats.plan import Plan, dump


def overlooked(plan: Plan, archive: Archive, message: str) -> list[str]:
    """Players and teams the fan named that the plan never mentions."""
    text = dump(plan.model_copy(update={"want": ""}))
    seasons = archive.seasons.values()
    knicks = {name for season in seasons for name in season.players("NYK")}
    pool = sorted({name for season in seasons for name in season.players("all")})
    used = {name for m in mentions(pool, text) for name in m.choices}
    # An opponent's surname can be an ordinary word ("battle"), so he needs a full name or nickname.
    # A story already covers everyone who scored in the game.
    said = [
        m.choices[0]
        for m in mentions(pool, message)
        if not plan.story
        and len(m.choices) == 1
        and (
            m.choices[0] in knicks
            or " " in (words := message[m.start : m.end])
            or words.lower() in NICKNAMES
        )
    ]
    # Naming the day of a game already says who it was against.
    days = set(re.findall(r"\d{4}-\d\d-\d\d", text))
    dated = {
        game["opponent"] for season in seasons for game in season.team_games if game["date"] in days
    }
    teams = team_ids_in_text(message) - team_ids_in_text(text) - dated - {"NYK"}
    return [*dict.fromkeys(name for name in said if name not in used), *sorted(teams)]


def absent(plan: Plan, archive: Archive) -> str:
    """Players the plan asks about who never appeared in that season."""
    text = dump(plan.model_copy(update={"want": "", "claim": ""}))
    pool = sorted({n for season in archive.seasons.values() for n in season.players("all")})
    named = {m.choices[0] for m in mentions(pool, text) if len(m.choices) == 1}
    asked = {season for query in plan.queries for season in query.season or [archive.current]}
    return " ".join(
        f"{name} has not appeared in a {season} game."
        for season in sorted(asked)
        for name in sorted(named - set(archive.seasons[season].players("all")))
    )
