"""Rankings and comparisons in a reply, checked by arithmetic.

The model only says who is compared with whom, and on what. Code decides whether it is true.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from app.conversation.stat_sheet import STATS, Sheet

_RECORDS = {
    "record": r"(?:are|finished) (\d+-\d+)",
    "close_record": r"(\d+-\d+) in games decided by five",
    "blowout_record": r"(\d+-\d+) in games decided by ten",
    "home_record": r"(\d+-\d+) at home",
    "road_record": r"(\d+-\d+) on the road",
    "last10_record": r"(\d+-\d+) in their last 10",
    "winning_teams_record": r"(\d+-\d+) against teams with winning",
}
_GROUPS = {"everyone": "", "starters": "starter", "bench": "bench"}
_RELATIONS = {"highest", "lowest", "above", "below", "only_up", "only_down"}

TRIGGER = re.compile(
    r"\b(?:(?!rest\b|test\b|interest|honest\b|west\b|east\b|guest|latest|request|suggest|invest)\w{2,}est|"
    r"most|least|best|worst|only|main|next|nobody|no one|"
    r"any(?:one|body) else|every(?:one|body) else|"
    r"(?:more|less|fewer)(?= [^.!?]*\bthan\b)|"
    r"(?:better|worse|bigger|smaller|higher|lower|further|steeper|larger)\b|"
    r"second|third|losing|winning (?!teams?|records?)|(?:the|that) one|ahead|leads?|edge|"
    r"no (?:other|starter|wing|guard))\b",
    re.I,
)

EXTRACT = """You find ranking claims in a basketball chat reply so a program can check them. Copy \
what the reply claims. Never judge whether it is right.

Return JSON: {"claims": [{"quote", "who", "stat", "season", "relation", "than", "except"}]}

Only list a claim that does one of these:
- ranks someone against other players: highest, lowest, most, main, next, only one, the one who.
- says one named player is above or below another named player on a stat.
- calls a record losing or winning, or says home or road is better.
Skip everything else: a number on its own, up or down from last season, above or below league \
average, advice, opinions, predictions, guesses, and anything not about the stats below. Skip it \
if the reply doesn't say or clearly mean one of these stats. Most replies have no claims or one.

- quote: the exact words from the reply.
- who: a player's full name, or "team".
- stat for a player: three_pct, threes (attempts), ts (true shooting), points, minutes, rebounds, \
assists, plus_minus. For the team: record, close_record, blowout_record, home_record, road_record, \
last10_record, winning_teams_record.
- season: "now", "last", or "change" when it is about who rose or fell the most.
- relation: "highest", "lowest", "above", "below", "only_up" or "only_down".
- than: a list of players' full names, "everyone", "starters", "bench", ".500", "home_record" or \
"road_record".
- except: players the reply already ranked ahead of him, or [].

Examples:
"Hart has dropped the hardest from three" is {"who": "Josh Hart", "stat": "three_pct", "season": \
"change", "relation": "lowest", "than": "everyone"}. When the fan is only talking about some \
players, than lists just those players.
"the one starter whose plus-minus went up" is season change, relation only_up, than starters.
"a losing road record" is who team, stat road_record, relation below, than ".500".
"Towns leads, and Hart is next on the boards" makes Hart highest, than everyone, except Towns.

Players: Jalen Brunson, Karl-Anthony Towns (KAT), Mikal Bridges, Landry Shamet, OG Anunoby, Josh \
Hart, Miles McBride (Deuce), Andre Drummond, Tyler Kolek, Jose Alvarado."""


# "The one I'd move" is an opinion. "The one who improved" is a claim about everyone else.
_MINE = (
    r"(?!(?:\w+ ){0,2}(?:that |which )?"
    r"(?:worr(?:y|ies)|scares?|bugs?|bothers?|i|i'd|i'll|you|you'd|we|we'd|they)\b)"
)
_ALONE = re.compile(
    rf"\b(?:the|that) (?:one|only) {_MINE}|\b(?:are|were) the (?:ones|two|three) {_MINE}|"
    r"\b(?:specific to|just) (?:those|these) (?:two|three)\b|\b(?:nobody|no one) else\b",
    re.I,
)
ALONE_NOTE = (
    "Don't say someone is the one or the only one. Others may be too. Just say what he is doing."
)


def singles_out(text: str) -> bool:
    return bool(_ALONE.search(text.replace("\u2019", "'")))


def needs_check(text: str) -> bool:
    return bool(TRIGGER.search(text.replace("\u2019", "'")))


def request(reply: str, message: str, earlier: tuple[str, str] | None) -> list[dict[str, Any]]:
    before = f"Earlier fan: {earlier[0]}\nEarlier reply: {earlier[1]}\n" if earlier else ""
    return [
        {"role": "system", "content": EXTRACT},
        {"role": "user", "content": f"{before}Fan: {message}\nReply: {reply}"},
    ]


def claims_in(raw: str) -> list[dict[str, Any]]:
    try:
        found = json.loads(raw[raw.index("{") : raw.rindex("}") + 1]).get("claims")
    except (ValueError, AttributeError):
        return []
    return [claim for claim in found if isinstance(claim, dict)] if isinstance(found, list) else []


def _record(sheet: Sheet, stat: str, season: str) -> tuple[str, float] | None:
    match = re.search(_RECORDS[stat], sheet.team[season == "last"])
    if not match:
        return None
    won, lost = map(int, match[1].split("-"))
    return (match[1], won / (won + lost)) if won + lost else None


def _team_problem(sheet: Sheet, claim: dict[str, Any], quote: str) -> str | None:
    stat, season, relation, than = (claim.get(k) for k in ("stat", "season", "relation", "than"))
    if stat not in _RECORDS or season not in ("now", "last") or relation not in ("above", "below"):
        return None
    mine = _record(sheet, stat, season)
    if not mine or any(said != mine[0] for said in re.findall(r"\d+-\d+", quote)[:1]):
        return None
    if than == ".500":
        other = ("an even record", 0.5)
    elif than in _RECORDS:
        other = _record(sheet, than, season)
    else:
        return None
    if not other or mine[1] == other[1] or (mine[1] > other[1]) == (relation == "above"):
        return None
    side = "better" if mine[1] > other[1] else "worse"
    return f"{mine[0]} is {side} than {other[0]}."


def _player_problem(sheet: Sheet, claim: dict[str, Any], who: str) -> str | None:
    stat, season, relation = (claim.get(k) for k in ("stat", "season", "relation"))
    if stat not in STATS or season not in ("now", "last", "change") or relation not in _RELATIONS:
        return None
    if relation.startswith("only") and season != "change":
        return None
    than = claim.get("than")
    than = [than] if isinstance(than, str) else than
    if not isinstance(than, list):
        return None
    names = {n for n in than if isinstance(n, str) and n in sheet.players}
    for group in than:
        if isinstance(group, str) and group in _GROUPS:
            names |= {
                n for n in sheet.listed or sheet.players if _GROUPS[group] in sheet.players[n][0]
            }
    ahead = claim.get("except")
    names -= {who, *(n for n in (ahead if isinstance(ahead, list) else []) if isinstance(n, str))}
    mine = sheet.value(who, stat, season)
    field = {n: v for n in sorted(names) if (v := sheet.value(n, stat, season)) is not None}
    if mine is None or not field:
        return None
    label = ("change in " if season == "change" else "") + STATS[stat][0]
    label += " last season" if season == "last" else ""
    if relation.startswith("only"):
        up = relation == "only_up"
        also = [n for n, v in field.items() if (v > 0 if up else v < 0)]
        if (mine > 0 if up else mine < 0) and not also:
            return None
        return f"{', '.join(also) or who} also went {'up' if up else 'down'} in {STATS[stat][0]}."
    high = relation in ("highest", "above")
    top = (max if high else min)(field, key=lambda n: field[n])
    if mine >= field[top] if high else mine <= field[top]:
        return None
    side = "higher" if high else "lower"
    return f"{top} is {side} than {who} in {label}, {field[top]:g} against {mine:g}."


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]{3,}|\d+(?:\.\d+)?", text.lower())) - {
        "the",
        "and",
        "his",
        "has",
        "that",
    }


def wrong_claims(
    sheet: Sheet, claims: Sequence[dict[str, Any]], pieces: Sequence[tuple[str, bool]]
) -> tuple[list[tuple[str, bool]], list[str]]:
    """Block the sentence behind each false comparison, and say what is true instead."""
    checked, notes = list(pieces), []
    for claim in claims:
        quote, who = claim.get("quote"), claim.get("who")
        if not isinstance(quote, str) or not isinstance(who, str):
            continue
        if not all(isinstance(claim.get(k), str) for k in ("stat", "season", "relation")):
            continue
        problem = None
        if who == "team":
            problem = _team_problem(sheet, claim, quote)
        elif who in sheet.players:
            problem = _player_problem(sheet, claim, who)
        if not problem:
            continue
        exact = [i for i, (text, _) in enumerate(checked) if quote.strip(" .") in text]
        ranked = [i for i, (text, _) in enumerate(checked) if needs_check(text)]
        said = _words(quote)
        if not exact and not said & set().union(*(_words(text) for text, _ in checked)):
            continue
        choices = exact or ranked or range(len(checked))
        worst = max(choices, key=lambda i: len(said & _words(checked[i][0])))
        checked[worst] = (checked[worst][0], False)
        notes.append(problem)
    return checked, notes
