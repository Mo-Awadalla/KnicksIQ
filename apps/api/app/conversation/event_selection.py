"""Resolve a request for a particular scoring play before bounding the evidence."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, NamedTuple

from app.models.game import Game
from app.models.game_event import GameEvent
from app.services.event_scores import cumulative_score
from app.services.player_identity import named_players
from app.services.team_aliases import team_ids_in_text

if TYPE_CHECKING:
    from app.services.analyst_tools import AnalystTools

_ORDER = re.compile(
    r"\b(first|opening|last|final)\b(?!\s+(?:quarter|half|period|overtime|OT|game|"
    r"(?:\w+ )?(?:minutes?|seconds?))\b)",
    re.I,
)
_CHANGE = re.compile(
    r"\blead (?:first |last )?(?:change[ds]?|switch(?:ed|es)?|flip(?:s|ped)?)\b", re.I
)
_LEAD = re.compile(
    r"\b(?:(?:first|last|final|opening) lead|(?:take|took|taking|grab(?:bed)?|regain(?:ed)?) "
    r"(?:the |their |its )?lead|(?:gave|gives?|giving) (?:\w+ ){1,4}(?:the |a )lead|"
    r"(?:put|puts|move[ds]?|sent|push(?:ed|es)?|got|went|go|pull(?:ed)?) "
    r"(?:\w+ ){0,4}(?:ahead|in front)|go[- ]ahead)\b",
    re.I,
)
_THREE = re.compile(
    r"\b(?:3[- ]?pt|(?:three|3)[- ]pointer|trey|(?:three|3)[- ]point (?:shot|jumper|basket)|"
    r"(?:made|hit|opening|first|last|final|a|that) (?:three|3)"
    r"(?=$|[?,.]| (?:by|of|in|vs|for|from|on|at|with|to|against|that|and)\b))\b",
    re.I,
)
_STYLE = re.compile(r"\b(dunk|lay[- ]?up|floater|jumper|tip[- ]?in|hook|fadeaway)\b", re.I)
_BASKET = re.compile(r"\b(?:basket|bucket|field goal|fg|made shot|shot made)\b", re.I)
_SCORING = re.compile(
    r"\b(?:scoring play|score[ds]? (?:first|last)|first points|opened the scoring)\b", re.I
)
_MAKE = re.compile(r"\b(?:made|makes?|hits?|sank|knocked down|drained|buried)\b", re.I)
_SHOW = re.compile(
    r"\b(?:show|find|give|describe|pull up|when|what time|play[- ]by[- ]play)\b", re.I
)
_NON_EVENT = re.compile(
    r"\b(?:should|would|could|want|prefer|think|opinion|your take|if|why|strategy|draw up|"
    r"design|best|worst|biggest|largest|season average|per game|what is a|what counts as|"
    r"percentage|average|attempts?|total|who leads?|who led|rate|last season|for good)\b",
    re.I,
)
_MISS = re.compile(r"\b(?:miss|missed|misses|no basket)\b", re.I)
_EXAMPLE = re.compile(
    r"\b(?:an?|one|first|last|final|that) (turnover|rebound|foul|missed shot|"
    r"jump ball|timeout|substitution)\b",
    re.I,
)


@dataclass(frozen=True)
class EventRequest:
    action: Literal["lead", "change", "field_goal", "score", "free_throw", "example"]
    order: Literal["first", "last", "all", "count"]
    team: str | None
    style: str | None = None


def _actor(question: str, lead: bool) -> str | None:
    # Only interpret the subject of a scoring verb or a possessive as the scorer.
    # "The Knicks game against Boston" identifies the fixture, not who scored.
    for match in re.finditer(
        r"\b(?:put|moved|sent|gave|give|pushed|for|by) ((?:the )?\w+(?: \w+){0,2}?)"
        r"(?= (?:ahead|in front|the lead|their|its|in|on|at|against|vs)\b|[?.,]|$)|"
        r"\b((?:\w+ ){0,2}\w+)(?:['’]s?| ) *(?=(?:(?:first|last|final) )?"
        r"(?:took|take|grabbed|go|went|scored|made|hit|basket|field goal|bucket|lead)\b)",
        question,
        re.I,
    ):
        subject = match[1] or match[2]
        if re.search(r"\b(?:we|us|our)\b", subject, re.I):
            return "NYK"
        if len(teams := team_ids_in_text(subject)) == 1:
            return next(iter(teams))
    if lead and not re.search(r"\b(?:which team|who (?:took|scored|went|led))\b", question, re.I):
        return "NYK"
    return None


def event_request(question: str) -> EventRequest | None:
    if _NON_EVENT.search(question) or re.search(r"\b(?:reports?|recaps?)\b", question, re.I):
        return None
    position = _ORDER.search(question)
    order: Literal["first", "last", "all", "count"] = (
        "last" if position and position[1].lower() in {"last", "final"} else "first"
    )
    if _CHANGE.search(question):
        if re.search(r"\b(?:count|how many|how often|number of)\b", question, re.I):
            order = "count"
        elif not position:
            order = "all"
        return EventRequest("change", order, None)
    if re.search(r"\b(?:how many|percent)\b", question, re.I):
        return None
    lead = _LEAD.search(question)
    scoring = _SCORING.search(question)
    if not (position or _SHOW.search(question) or scoring or lead):
        return None
    if (example := _EXAMPLE.search(question)) and re.search(
        r"\b(?:play[- ]by[- ]play|possessions?|show me|find me|give me)\b", question, re.I
    ):
        kind = example[1].lower().replace(" ", "_")
        return EventRequest("example", order, _actor(question, False), kind)
    if _MISS.search(question):
        return None
    style = _STYLE.search(question)
    shot = "3pt" if _THREE.search(question) else style[1].lower() if style else None
    if lead:
        if not position and not re.search(
            r"\b(?:when|who|what|which|show|describe)\b", question, re.I
        ):
            return None
        return EventRequest("lead", order if position else "all", _actor(question, True), shot)
    if re.search(r"\bfree throw\b", question, re.I) and _MAKE.search(question):
        return EventRequest("free_throw", order, _actor(question, False))
    if (
        _BASKET.search(question)
        or shot
        or (_MAKE.search(question) and re.search(r"\bshot\b", question, re.I))
    ):
        return EventRequest("field_goal", order, _actor(question, False), shot)
    if scoring:
        return EventRequest("score", order, _actor(question, False))
    return None


def _made(event: GameEvent) -> bool:
    return (
        event.event_type in {"made_shot", "free_throw"}
        and event.shot_result != "missed"
        and not _MISS.search(event.description)
    )


def _matches(event: GameEvent, request: EventRequest) -> bool:
    if request.team and event.team_id != request.team:
        return False
    if request.action == "example":
        return request.style == event.event_type
    if (request.action == "field_goal" or request.style) and event.event_type != "made_shot":
        return False
    if request.action == "free_throw" and event.event_type != "free_throw":
        return False
    if request.style == "3pt":
        return event.shot_type == "3pt" or (
            event.shot_type in (None, "unknown") and bool(_THREE.search(event.description))
        )
    if request.style:
        return re.sub("[- ]", "", request.style) in re.sub("[- ]", "", event.description.lower())
    return True


def _verified_score(event: GameEvent, game: Game, before: tuple[int, int]) -> bool:
    home = event.home_score - before[0]
    away = event.away_score - before[1]
    if event.team_id == game.home_team_id and away == 0:
        points = home
    elif event.team_id == game.away_team_id and home == 0:
        points = away
    else:
        return False
    if event.event_type == "free_throw":
        return points == 1
    if event.shot_type in {"2pt", "3pt"}:
        return event.shot_type == f"{points}pt"
    return points in {2, 3}


def event_players(tools: AnalystTools, players: list[int]) -> list[int]:
    # A prior play can identify "his" next basket, but its scorer is not a
    # filter on a new "who scored?" question about the same game.
    if (
        players
        and tools.state["scope_origin"] == "verified_followup"
        and re.search(r"\b(?:who|which player)\b", tools.question, re.I)
        and not re.search(r"\b(?:him|his|he)\b", tools.question, re.I)
    ):
        roster = {p.full_name for _, p in tools.rows if p.id in players}
        if not named_players(roster, tools.question):
            return []
    return players


class Selection(NamedTuple):
    plays: list[GameEvent]
    scoreboard: list[GameEvent]


def select_events(
    request: EventRequest,
    game: Game,
    events: list[GameEvent],
    eligible: list[GameEvent],
    players: list[int],
) -> Selection | None:
    """Use all prior scores, including outside the period/player filter, to resolve a lead.

    None denotes an unverified selection, distinct from a verified zero changes.
    The opening lead isn't a change. A tie doesn't forget the previous leader.
    """
    if not eligible:
        return None
    lead = request.action in {"lead", "change"}
    selected: list[GameEvent] = []
    scoreboard: list[GameEvent] = []
    saw_score = False
    score = (0, 0)
    leader = 0
    window = {event.id for event in eligible}
    end = eligible[-1]
    for event in events:
        if event.period > end.period or (
            event.period == end.period and event.sequence > end.sequence
        ):
            break
        before = score
        score = cumulative_score(event, before)
        # A review can cancel a provisional make at the same clock. Look
        # through the dead ball rather than certifying the first posted score.
        if selected and request.action != "example" and score != before:
            if score[0] < before[0] or score[1] < before[1]:
                return None
            if request.order == "first":
                break
        previous_leader = leader
        margin = score[0] - score[1]
        if margin:
            leader = 1 if margin > 0 else -1
        if lead and before != score:
            scoreboard.append(event)
        if event.id not in window:
            continue
        if selected and request.order == "first":
            continue
        if lead:
            made = _made(event)
            if score == before and not made:
                continue
            if not made or not _verified_score(event, game, before):
                return None
            saw_score = True
            if not margin or (before[0] - before[1]) * margin > 0:
                continue
            if request.action == "change" and previous_leader != -leader:
                continue
        if (players and event.player_id not in players) or not _matches(event, request):
            continue
        if not lead and request.action != "example":
            if not _made(event):
                continue
            if not (event.home_score or event.away_score):
                return None
            if before != (0, 0) and not _verified_score(event, game, before):
                return None
        if not event.description.strip() and (not event.player_name or request.action == "example"):
            return None
        if request.order == "last":
            selected.clear()
        selected.append(event)
        if request.action == "example" and request.order == "first":
            break
    if request.order == "count" and not saw_score:
        return None
    return Selection(selected, scoreboard)
