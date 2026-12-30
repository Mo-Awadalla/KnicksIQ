"""The season at a glance, for opinions. Built from the same rows as every other answer."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache

from app.services.player_identity import display_names
from app.stats.archive import Archive, SeasonRows
from app.stats.expressions import Row
from app.stats.facts import TEAM, Fact, listing
from app.stats.plan import Plan, run
from app.stats.splits import LAST_REGULAR, splits

ROTATION = 11
Wording = Mapping[str, tuple[str, str, str]]
# key: which games, how a fan would say it, and the words to add when he can't tell.
_RECORDS = {
    "record": ("True", "", ""),
    "home": ("home", r"\bhome\b|garden|msg", "at home"),
    "road": ("not home", r"\broad\b|\baway\b", "on the road"),
    "close": (
        "abs(margin) <= 5",
        r"\bfive\b|\b5\b|close|tight|nail",
        "in games decided by five or fewer",
    ),
    "blowouts": (
        "abs(margin) >= 10",
        r"\bten\b|\b10\b|double|blowout|lopsided",
        "in games decided by ten or more",
    ),
    "last10": ("games_ago <= 10", r"last (?:10|ten)", "in the last 10"),
}
_EARLIER = (r"last (?:season|year)|20\d\d-\d\d|title|that (?:season|year)", "last season")
_PLAYER = {
    "points": ("avg(points)", "", "points a game"),
    "rebounds": ("avg(rebounds)", "", "rebounds a game"),
    "assists": ("avg(assists)", "", "assists a game"),
    "steals": ("avg(steals)", "", "steals a game"),
    "turnovers": ("avg(turnovers)", "", "turnovers a game"),
    "minutes": ("avg(minutes)", "", "minutes a game"),
    "three_pct": ("pct(threes, threes_att)", "%", "from three"),
    "three_att": ("avg(threes_att)", "", "threes attempted a game"),
    "ts": ("ts()", "%", "true shooting"),
    "plus_minus": ("avg(plus_minus)", "", "plus-minus a game"),
}
_SCORING = {
    "scored": ("avg(points)", "", "points a game"),
    "allowed": ("avg(opp_points)", "", "points allowed a game"),
    "margin": ("avg(margin)", "", "point margin a game"),
    "assists": ("avg(assists)", "", "team assists a game"),
    "rebounds": ("avg(rebounds)", "", "team rebounds a game"),
    "opp_rebounds": ("avg(opp_rebounds)", "", "opponent rebounds a game"),
    "turnovers": ("avg(turnovers)", "", "team turnovers a game"),
    "three_pct": ("pct(threes, threes_att)", "%", "team shooting from three"),
    "opp_three_pct": ("pct(opp_threes, opp_threes_att)", "%", "opponents from three"),
}


def _plan(season: str) -> Plan:
    records = {
        f"{key}_{side}": f"count({'won' if side == 'w' else 'not won'} and ({rule}))"
        for key, (rule, _, _) in _RECORDS.items()
        for side in "wl"
    }
    clutch = "clutch and kind == 'shot' and team == 'NYK'"
    return Plan.model_validate(
        {
            "queries": [
                {
                    "id": "team",
                    "rows": "team_games",
                    "season": season,
                    "select": records | {"games": "count()"},
                },
                {
                    "id": "scoring",
                    "rows": "team_games",
                    "season": season,
                    "select": {key: rule for key, (rule, _, _) in _SCORING.items()},
                },
                {
                    "id": "clutch",
                    "rows": "plays",
                    "season": season,
                    "select": {
                        "made": f"count(made and {clutch})",
                        "shots": f"count({clutch})",
                        "games": "distinct(date, clutch)",
                    },
                },
                {
                    "id": "players",
                    "rows": "player_games",
                    "season": season,
                    "group": "player",
                    "select": {"total": "sum(minutes)", "games": "count()"}
                    | {"starts": "count(starter)"}
                    | {key: rule for key, (rule, _, _) in _PLAYER.items()},
                    "order": "-total",
                },
            ]
        }
    )


Scopes = tuple[tuple[str, str], ...]


def _figures(row: Row, wording: Wording, prefix: str, when: Scopes, about: str = "") -> list[Fact]:
    return [
        Fact(prefix + key, f"{row[key]:.1f}{unit}", label, when, about=about)
        for key, (_, unit, label) in wording.items()
        if row[key] is not None
    ]


@dataclass(frozen=True)
class Sheet:
    facts: tuple[Fact, ...]
    text: str


def _season(
    archive: Archive, season: str, when: Scopes, roster: list[str] | None
) -> tuple[list[Fact], list[str], list[str]]:
    # "s27." cannot be mistaken for a figure calculated for this message.
    prefix = f"s{season[-2:]}."
    tables = run(_plan(season), archive).tables
    team: Row = tables["team"].rows[0]
    if not team["games"]:
        return [], [], []
    records = dict(_RECORDS)
    if any(game["phase"] == "playoffs" for game in archive.seasons[season].team_games):
        rule, _, _ = records["last10"]
        records["last10"] = (rule, r"end of the regular|regular.season", LAST_REGULAR)
    facts = [
        Fact(
            prefix + key,
            f"{team[f'{key}_w']}-{team[f'{key}_l']}",
            "wins-losses",
            (((cue, words), *when) if words else when),
        )
        for key, (_, cue, words) in records.items()
    ]
    facts += _figures(tables["scoring"].rows[0], _SCORING, prefix, when, TEAM)
    clutch = tables["clutch"].rows[0]
    if clutch["shots"]:
        scope = (r"clutch|late|close", "in the clutch")
        made = f"{clutch['made']} of {clutch['shots']}"
        label = f"shots made over {clutch['games']} games"
        facts.append(Fact(prefix + "clutch_shots", made, label, (scope, *when), about=TEAM))
    rows = tables["players"].rows
    chosen = [r for r in rows if r["player"] in roster] if roster else rows[:ROTATION]
    names = [row["player"] for row in chosen]
    short_names = dict(zip(names, display_names(names), strict=True))
    keys = {
        name: "".join(c for c in short.lower() if c.isalnum())
        for name, short in short_names.items()
    }
    more, comparisons = splits(
        archive, season, prefix, when, chosen, list(keys.items()), short_names
    )
    lines = [f"Team: {listing(facts)}.", *comparisons]
    facts += more
    for row in chosen:
        key = prefix + keys[row["player"]]
        mine = [
            Fact(f"{key}.games", str(row["games"]), "games", when, about=row["player"]),
            Fact(f"{key}.starts", str(row["starts"]), "starts", when, about=row["player"]),
            *_figures(row, _PLAYER, f"{key}.", when, row["player"]),
        ]
        facts += mine
        lines.append(f"{row['player']}: {listing(mine)}.")
    return facts, lines, names


@lru_cache(maxsize=4)
def _build(now: SeasonRows, before: SeasonRows | None) -> Sheet:
    seasons = {rows.season: rows for rows in (now, before) if rows}
    archive = Archive(seasons, now.season)
    facts, lines, roster = _season(archive, now.season, (), None)
    text = [f"This season, {now.season} regular season so far.", *lines]
    if before:
        old, old_lines, _ = _season(archive, before.season, (_EARLIER,), roster)
        facts += old
        text += [f"Last season, {before.season} regular season.", *old_lines]
    return Sheet(tuple(facts), "\n".join(text))


def sheet(archive: Archive) -> Sheet:
    """Published rows never change, so one build serves every request for that release."""
    earlier = sorted(season for season in archive.seasons if season < archive.current)
    before = archive.seasons[earlier[-1]] if earlier else None
    return _build(archive.seasons[archive.current], before)
