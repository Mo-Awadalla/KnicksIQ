from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from app.conversation.domain import Exchange
from app.conversation.publication import EntityNames
from app.models.box_score import PlayerGameStat
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.models.player import Player
from app.services.query_operations import normalize_text
from app.services.query_players import resolve_player_mentions
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

_FAN_NAMES = {
    "kat": "Karl-Anthony Towns",
    "mitch": "Mitchell Robinson",
    "deuce": "Miles McBride",
    "jb": "Jalen Brunson",
    "og": "OG Anunoby",
}


@dataclass(frozen=True)
class FanRequest:
    question: str
    premise: str = ""


_BOUNDARY = re.compile(
    r"(?<!\b[A-Z])[.!;]\s+|[—–]\s+|,\s+(?:but |so )?(?="
    r"should|would|could|why|what if|is that|does that|do you|was that|can we)"
    r"|\s+(?:but|so)\s+(?=should|would|could|why|what if|does that|do you)",
    re.I,
)
_PERFORMANCE = re.compile(
    r"\b(?:scored|averaged|recorded|posted|finished|hit|missed|won|lost|shot|"
    r"committed|dropped|grabbed|started|went|pulled down)\b|"
    r"\b(?:had|made|put up|with|down)\b.{0,25}\d|\d+\s*(?:%|points?|rebounds?|assists?)",
    re.I,
)
_DECISION = re.compile(
    r"\b(?:should(?:n t)?|would(?:n t)?|why not|do you|what if|how would|"
    r"does (?:that|this|a |it )|was(?:n t)? (?:that|keeping|trusting|playing|sitting|starting)|"
    r"do .{1,48} (?:overrate|underrate|matter)|worth|smart|good call|mistake|"
    r"pure noise|too much|better fit|a bad fit|a good fit|right call)\b"
)
_EVIDENCE_ASK = re.compile(
    r"\b(?:how many|how often|how much|who (?:scored|led|won|had)|"
    r"what (?:was|were|did)|(?:show|find|give) me|verify|check|confirm|"
    r"what percentage|which game|when did|did .{0,50} actually|"
    r"(?:with|using|give me|back .{1,10} with) (?:the )?(?:numbers|stats|evidence))\b"
)


def fan_request(message: str) -> FanRequest:
    """Separate supplied context from a decision. Never drop an earlier question."""
    parts = _BOUNDARY.split(message)
    if len(parts) < 2 or "?" in "".join(parts[:-1]):
        return FanRequest(message)
    ask = parts[-1].strip()
    premise = " ".join(parts[:-1])
    q = normalize_text(ask)
    if _EVIDENCE_ASK.search(q):
        if (
            re.match(r"^(?:i think|i feel|my take|i believe)\b", normalize_text(premise))
            and not re.search(
                r"\d|\b(?:season|against|playoffs?|last|first|home|away)\b", premise, re.I
            )
            and re.search(r"\b(?:season|playoffs?)\b", q)
            and not re.search(r"\b(?:he|him|his|they|those|their|that|it)\b", q)
        ):
            return FanRequest(ask)
        return FanRequest(message)
    if (
        _PERFORMANCE.search(premise)
        and _DECISION.search(q)
        and not _EVIDENCE_ASK.search(normalize_text(premise))
        and not re.match(r"^(?:if|suppose|imagine|what if|say)\b", premise, re.I)
    ):
        return FanRequest(ask, premise)
    return FanRequest(message)


def illustrative_example(message: str) -> bool:
    return bool(
        re.search(
            r"\b(?:what|how) (?:could|can|would) (?:i|you) (?:show|illustrate|demonstrate)\b",
            message,
            re.I,
        )
        and not re.search(r"\b(?:actual|real|specific|from the game|last night)\b", message, re.I)
    )


def compares_total_to_average(question: str, history: tuple[Exchange, ...]) -> bool:
    return bool(
        history
        and history[-1].reply.status == "complete"
        and re.search(r"\b(?:per game|ppg|rpg|apg|average)\b", normalize_text(history[-1].message))
        and re.search(r"\b(?:same as|difference between|different from)\b", question, re.I)
        and re.search(r"\b(?:all season|season total|the whole season)\b", question, re.I)
    )


def roster_aliases(names: list[str]) -> dict[str, str]:
    labels = set(names)
    return {
        alias: label
        for alias, full_name in _FAN_NAMES.items()
        if (label := full_name if full_name in labels else full_name.rsplit(" ", 1)[-1]) in labels
    }


def missing_play_target(message: str, names: list[str], season: str) -> str | None:
    """Only a named target, not an opponent or a hypothetical comparison."""
    if not names:
        return None
    aliases = roster_aliases(names)
    for alias, player in _FAN_NAMES.items():
        if alias in aliases:
            continue
        target = rf"(?:{alias}|{re.escape(player)})"
        if re.search(rf"\b(?:for|post up|get|run through) {target}\b", message, re.I):
            return (
                f"I don't see any regular-season minutes for {player} with the Knicks in {season}. "
                f"Want a play for {names[0]} instead?"
            )
    return None


def with_roster_names(text: str, names: list[str]) -> str:
    """The same words with each nickname or full name as the roster writes it."""
    labels = roster_aliases(names)
    full = {_FAN_NAMES[alias]: label for alias, label in labels.items()}
    for said, label in (full | labels).items():
        text = re.sub(rf"\b{re.escape(said)}\b", label, text, flags=re.I)
    return text


_QUIZZES = tuple(
    f"Who led the Knicks in total {stat} in the regular season?"
    for stat in ("points", "assists", "rebounds", "steals", "blocks")
)


_READS = (
    (
        r"ball handl\w*|dribbl\w*|has the ball|defender beat",
        "A change of pace or direction can turn a defender's hips. Watch the handler's "
        "shoulder get past the defender while he keeps the dribble alive.",
    ),
    (
        r"switch(?:es|ing)?(?: on defense| back| everything)?(?! topics?)",
        "A switch trades assignments. A switch-back restores the original "
        "matchups. The opening is during the exchange, not a guaranteed mismatch afterward.",
    ),
    (
        r"screens?|pick and roll|point guard",
        "A point guard usually directs the offense. On a ball screen his teammate sets "
        "the screen, then can roll toward the basket for a pass if both defenders chase "
        "the ball handler.",
    ),
    (
        r"pace|per possession|defensive rating",
        "Compare points allowed per possession using points and possessions for every "
        "game. Shooting accuracy alone cannot adjust for pace.",
    ),
    (
        r"quarter|q[1-4]|[1-4]q",
        "Quarter margin means points scored in that quarter minus points allowed in that "
        "quarter. The scoreboard at the buzzer also includes earlier quarters.",
    ),
    (
        r"cut\w*|sag\w*|ignor\w*",
        "A timely cut can pull a helper away from the ball even "
        "without a pass. Cutting too soon can crowd the driver.",
    ),
    (
        r"pick and pop|stay\w* (?:attached|glued)|refus\w* to leave",
        "A screener who pops moves outside, not toward the rim. A defender staying "
        "attached covers the pop but gives up help on the drive.",
    ),
    (
        r"paint|kick\w*|driv\w*|corner|help\w*|weak ?side",
        "A paint touch can draw help and create a kickout. Name the defender who moved. "
        "If the corner defender stays home, his shooter is covered and the driver faces less help.",
    ),
    (
        r"roam\w*|guarding|matchup|best wing|on defense",
        "When a Knick is defending, his assignment is an opponent. If he helps off "
        "a shooter, the opponent can get a shot before the next defender rotates.",
    ),
    (
        r"cold|hot|streak\w*|keeps? missing",
        "Judge the look and the defender's position. A recent streak of makes or "
        "misses doesn't make the next shot due.",
    ),
    (
        r"blitz\w*|trap\w*|double\w*",
        "A trap puts two on the ball. The release pass is the first pass out of the "
        "trap. Look for the teammate the second defender left, before the next rotation.",
    ),
    (
        r"rebounds?|boards?",
        "Compare the shooting team to the team recovering the miss. The same team means "
        "an offensive rebound. Different teams mean a defensive rebound.",
    ),
    (
        r"offensive glass|crash\w*|chas\w* .{0,18}miss|getting back",
        "Sending a player after an offensive rebound improves second chances but "
        "leaves fewer defenders back. Getting back sacrifices that rebound.",
    ),
    (
        r"zone|box(?:ing)? out",
        "On a defensive rebound, find an opponent to box out. In a zone, guarding "
        "an area can make it harder to tell who should block out each opponent.",
    ),
    (
        r"assists?|dimes?",
        "An assist is a pass leading directly to a made basket. A dribble "
        "doesn't automatically cancel it. No assist on a missed shot.",
    ),
    (
        r"foul\w*|whistle|contact",
        "Drawing a foul means getting the defender to commit illegal contact. A reach "
        "doesn't guarantee a call or free throws. Legal defenders can slide or retreat. "
        "When officials allow contact, create separation instead of relying on the whistle.",
    ),
    (
        r"bonus|free throws?|shooting fouls?|penalt\w*",
        "An ordinary defensive foul away from a shot before the bonus means an inbound, "
        "not free throws. A shooting foul or a common defensive foul in the penalty "
        "does earn free throws.",
    ),
    (
        r"fast breaks?|(?:run|running|push|pushing) in transition",
        "Push before the defense gets set. If the defense is back or passing lanes are "
        "covered, slowing down avoids a forced shot or turnover.",
    ),
)


_ATTACK = re.compile(
    r"\b(?:we (?:have the ball|need (?:a bucket|to score))|(?:we|you) attack|our offense|"
    r"pick and (?:roll|pop)|draw(?:ing)? up|they (?:trap|blitz)|"
    r"(?:get|gets|getting|drive|drives|driving) (?:into|to) the (?:paint|lane|rim))\b"
)
_DEFEND = re.compile(
    r"\b(?:on defense|our defense|defensive (?:game )?plan|man to man|"
    r"(?:go|play|mix in|switch to) (?:a )?zone|need (?:a |one )?stop|"
    r"(?:guard|defend|cover) (?:the|their) (?:best|primary|top)|they have the ball)\b"
)


def _possession(current: str, previous: str) -> str:
    for q in (current, previous):
        attack, defend = _ATTACK.search(q), _DEFEND.search(q)
        if attack and defend:
            break
        if defend:
            return (
                "The opponent has the ball. The Knicks defend and box out on the miss. "
                "Explain what forces a miss or secures the rebound. Our shooting and spacing "
                "are irrelevant until we get the ball back."
            )
        if attack:
            return (
                "The Knicks have the ball. Follow the ball handler, a teammate and the "
                "opponent guarding him. If asked about risk, explain where the ball could be lost."
            )
    return ""


def court_context(message: str, history: tuple[Exchange, ...], *, strategy: bool) -> str:
    prior = history[-1].message if history else ""
    current, previous = normalize_text(message), normalize_text(prior)
    topic = f"{current} {previous}"
    notes = [note for terms, note in _READS if re.search(rf"\b(?:{terms})\b", topic)]
    if strategy and (side := _possession(current, previous)):
        notes.append(side)
    return " ".join(notes)


def quiz_turn(history: tuple[Exchange, ...], message: str) -> tuple[str, bool] | None:
    q = normalize_text(message)
    if re.fullmatch(r"(?:quiz me|give me (?:a |another )?quiz)(?: on (?:the |this )?season)?", q):
        asked = sum(any(question in item.reply.text for question in _QUIZZES) for item in history)
        return _QUIZZES[asked % len(_QUIZZES)], False
    if not history or history[-1].reply.status != "complete":
        return None
    if len(q.split()) > 6 or re.search(r"\b(?:why|how|what|when|show|change|stop|instead)\b", q):
        return None
    for question in _QUIZZES:
        if question in history[-1].reply.text:
            return question, True
    return None


def quiz_verdict(guess: str, subject: str | None, names: EntityNames) -> str:
    name = re.sub(
        r"^(?:(?:is|was) it|i think (?:it s|it was)|my guess is|i ll go with) ",
        "",
        normalize_text(guess),
    )
    matches = names.get(name)
    if not matches or len(matches) != 1 or not subject:
        return "Here's the answer."
    return "Right!" if subject in matches else "Not quite."


async def team_context(
    db: AsyncSession, release: DatasetRelease, message: str
) -> tuple[str, dict[str, Any], list[str]]:
    release_id = release.id
    players = await db.execute(
        select(
            Player,
            func.sum(PlayerGameStat.three_pointers_attempted),
            func.sum(PlayerGameStat.field_goals_attempted),
        )
        .join(PlayerGameStat, PlayerGameStat.player_id == Player.id)
        .join(Game, PlayerGameStat.game_id == Game.id)
        .where(
            PlayerGameStat.release_id == release_id,
            Game.release_id == release_id,
            Game.season_type == "regular",
            Game.status == "final",
            PlayerGameStat.team_id == "NYK",
            PlayerGameStat.minutes > 0,
        )
        .group_by(Player.id)
        .order_by(func.sum(PlayerGameStat.minutes).desc(), Player.id)
    )
    roster = []
    names = []
    for player, threes, attempts in players:
        roster.append(player)
        if len(names) == 10:
            continue
        role = player.full_name
        if player.position:
            role += f" ({player.position})"
        if attempts:
            if threes == 0:
                role += " inside the arc only"
            elif threes > attempts / 2:
                role += " mostly outside the arc"
            else:
                role += " inside and outside the arc"
        names.append(role)
    if not names:
        return "", {"scope": {}}, []
    aliases = roster_aliases([player.full_name for player in roster])
    resolved_message = message
    for alias, full_name in aliases.items():
        resolved_message = re.sub(rf"\b{alias}\b", full_name, resolved_message, flags=re.I)
    subjects, ambiguous = resolve_player_mentions(
        resolved_message, roster, typo_threshold=1.0, allow_fuzzy=False
    )
    context = (
        "Some Knicks teammates and where they took shots in the regular season:\n"
        + "\n".join(names)
        + "\nUse shot locations for offense only. Keep teammates on the same side. "
        "Refer to opponents by role. Don't claim that only one player has a skill."
    )
    if aliases:
        context += (
            "\nFan nicknames: "
            + ", ".join(f"{alias} means {name}" for alias, name in aliases.items())
            + "."
        )
    if re.search(
        r"\b(?:title|champions?|championship|contenders?|won it all|win it all)\b", message, re.I
    ):
        wins = await db.scalar(
            select(func.count())
            .select_from(Game)
            .where(
                Game.release_id == release_id,
                Game.season_type == "playoffs",
                Game.status == "final",
                ((Game.home_team_id == "NYK") & (Game.home_score > Game.away_score))
                | ((Game.away_team_id == "NYK") & (Game.away_score > Game.home_score)),
            )
        )
        if wins == 16:
            context += " The Knicks won the championship that season."
    scope = {"player_ids": subjects} if subjects and not ambiguous else {}
    surnames = [
        re.sub(r" (?:Jr\.?|Sr\.?|II|III|IV)$", "", p.full_name).rsplit(" ", 1)[-1] for p in roster
    ]
    counts = Counter(surnames)
    labels = [
        short if counts[short] == 1 else p.full_name
        for short, p in zip(surnames, roster, strict=True)
    ]
    return context, {"scope": scope, "release": release.version}, labels
