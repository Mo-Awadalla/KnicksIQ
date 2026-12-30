"""Prepared comparisons a take can stand on: wins against losses, lately, with and without."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.stats.archive import Archive
from app.stats.compare import comparisons
from app.stats.expressions import Row
from app.stats.facts import TEAM, Fact, listing, show
from app.stats.plan import Plan, run

LAST_REGULAR = "in the last 10 of the regular season"
KEY_PLAYERS = 6
RANKED = 4
Scopes = tuple[tuple[str, str], ...]
_MEASURES = {
    "points": ("avg(points)", "", "points a game"),
    "allowed": ("avg(opp_points)", "", "points allowed a game"),
    "margin": ("avg(margin)", "", "margin a game"),
    "fg_pct": ("pct(fgm, fga)", "%", "field goals"),
    "three_pct": ("pct(threes, threes_att)", "%", "from three"),
    "opp_three_pct": ("pct(opp_threes, opp_threes_att)", "%", "opponents from three"),
    "turnovers": ("avg(turnovers)", "", "turnovers a game"),
    "rebound_edge": ("avg(rebounds - opp_rebounds)", "", "rebound edge a game"),
}
_SIDES: dict[str, tuple[dict[str, Any], str, str]] = {
    "wins": ({"where": ["won"]}, r"\bw[io]n", "in wins"),
    "losses": ({"where": ["not won"]}, r"\blos[est]|defeat", "in losses"),
    "lately": ({"take": {"last": 10}}, r"last (?:10|ten)|lately", "in the last 10"),
    "season": ({}, "", ""),
}


def _query(name: str, season: str, extra: Mapping[str, Any]) -> dict[str, Any]:
    select = {key: rule for key, (rule, _, _) in _MEASURES.items()}
    base = {"id": name, "rows": "team_games", "season": season, "select": select}
    return base | {"select": select | {"games": "count()"}} | dict(extra)


def _amount(_query_id: str, name: str, difference: float) -> str:
    suffix = " percentage points" if _MEASURES.get(name, ("", "", ""))[1] else ""
    return f"{difference:.1f}{suffix}"


def _worded(line: str) -> str:
    """Name each measure in words. A gap in games played is not worth a mention."""
    sides, _, parts = line.partition(": ")
    named = []
    for part in parts.split(", "):
        key, _, gap = part.partition(" ")
        if key in _MEASURES:
            named.append(f"{_MEASURES[key][2]} {gap}")
    return f"Compared, {sides}: {', '.join(named)}."


def _against(
    archive: Archive, season: str, prefix: str, when: Scopes, over: bool
) -> tuple[list[Fact], str]:
    facts: list[Fact] = []
    lines: list[str] = []
    for one, two in (("wins", "losses"), ("lately", "season")):
        plan = Plan.model_validate(
            {"queries": [_query(name, season, _SIDES[name][0]) for name in (one, two)]}
        )
        result = run(plan, archive)
        if min(result.tables[name].rows[0]["games"] for name in (one, two)) == 0:
            continue
        for name in (one, two):
            if name == "season":
                continue
            _, cue, words = _SIDES[name]
            if name == "lately" and over:
                # The playoffs came later, so these are not the latest games.
                cue, words = r"end of the regular|regular.season", LAST_REGULAR
            row = result.tables[name].rows[0]
            mine = [
                Fact(
                    f"{prefix}{name}.{key}",
                    f"{row[key]:.1f}{unit}",
                    label,
                    ((cue, words), *when),
                    about=TEAM,
                )
                for key, (_, unit, label) in _MEASURES.items()
                if row[key] is not None
            ]
            facts += mine
            lines.append(f"{words.capitalize()}: {listing(mine)}.")
        lines += [_worded(line) for line in comparisons(plan, result, _amount)[0]]
    return facts, "\n".join(lines)


def _record(row: Row) -> str:
    return f"{row['wins']}-{row['losses']}"


def _playoffs(archive: Archive, season: str, prefix: str) -> tuple[list[Fact], str]:
    base = {"rows": "team_games", "season": season, "phase": "playoffs"}
    count = {"wins": "count(won)", "losses": "count(not won)", "margin": "avg(margin)"}
    plan = Plan.model_validate(
        {
            "queries": [
                {"id": "all", **base, "select": count},
                {"id": "rounds", **base, "group": ["round", "opponent"], "select": count}
                | {"order": ["round"]},
            ]
        }
    )
    tables = run(plan, archive).tables
    whole = tables["all"].rows[0]
    if not whole["wins"] + whole["losses"]:
        return [], ""
    scope = ((r"playoff|postseason|title|championship|finals", "in the playoffs"),)
    facts = [
        Fact(f"{prefix}playoffs", _record(whole), "wins-losses", scope, about=TEAM),
        Fact(f"{prefix}playoff_margin", f"{whole['margin']:.1f}", "margin", scope, about=TEAM),
    ]
    series = [
        Fact(
            f"{prefix}round{row['round']}",
            _record(row),
            f"round {row['round']} against the {show(row['opponent'])}",
            about=TEAM,
        )
        for row in tables["rounds"].rows
    ]
    last = tables["rounds"].rows[-1]
    over = last["round"] == 4 and last["wins"] == 4
    ending = "They won the championship, so that season is finished." if over else ""
    facts += series
    return facts, f"Playoffs {season}: {listing(facts)}. {ending}".strip()


def _absences(
    archive: Archive, season: str, prefix: str, when: Scopes, players: Sequence[tuple[str, str]]
) -> tuple[list[Fact], str]:
    facts: list[Fact] = []
    for name, key in players[:KEY_PLAYERS]:
        select = {"wins": "count(won)", "losses": "count(not won)"}
        his = {"id": "his", "rows": "player_games", "season": season, "select": {"date": "date"}}
        his["where"] = [f"player == '{name}'"] if "'" not in name else [f'player == "{name}"']
        team = {"rows": "team_games", "season": season, "select": select}
        plan = Plan.model_validate(
            {
                "queries": [
                    his,
                    {"id": "played", **team, "where": ["date in his.date"]},
                    {"id": "missed", **team, "where": ["date not in his.date"]},
                ]
            }
        )
        tables = run(plan, archive).tables
        missed = tables["missed"].rows[0]
        if not missed["wins"] + missed["losses"]:
            continue
        played = ((r"\bwith\b|play|appear", "in games he played"), *when)
        out = ((r"without|miss|\bsat\b|\bout\b", "in games he missed"), *when)
        label = f"team record with {name}"
        facts.append(Fact(f"{prefix}{key}.with", _record(tables["played"].rows[0]), label, played))
        facts.append(
            Fact(f"{prefix}{key}.without", _record(missed), f"team record without {name}", out)
        )
    return facts, f"With and without: {listing(facts)}." if facts else ""


def _rankings(rows: Sequence[Row], names: Mapping[str, str]) -> str:
    """Who is lowest, already sorted, so a take about the weakest link starts in the right place."""
    lines = []
    for key, label, unit in (("plus_minus", "plus-minus a game", ""), ("ts", "true shooting", "%")):
        known = sorted((r for r in rows if r[key] is not None), key=lambda r: r[key])
        low = ", ".join(f"{names[r['player']]} {r[key]:.1f}{unit}" for r in known[:RANKED])
        best = known[: -RANKED - 1 : -1]
        high = ", ".join(f"{names[r['player']]} {r[key]:.1f}{unit}" for r in best)
        lines.append(f"Rotation {label}, lowest first: {low}. Highest first: {high}.")
    return "\n".join(lines)


def splits(
    archive: Archive,
    season: str,
    prefix: str,
    when: Scopes,
    rows: Sequence[Row],
    players: Sequence[tuple[str, str]],
    short: Mapping[str, str],
) -> tuple[list[Fact], list[str]]:
    title, playoffs = _playoffs(archive, season, prefix)
    facts, against = _against(archive, season, prefix, when, bool(title))
    missed, absences = _absences(archive, season, prefix, when, players)
    lines = [against, _rankings(rows, short), absences, playoffs]
    return [*facts, *title, *missed], [line for line in lines if line]
