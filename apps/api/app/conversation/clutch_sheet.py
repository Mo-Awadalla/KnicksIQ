"""What the chat knows about closing games, and whether a sentence matches it.

A question about closing gets this instead of the season sheet. Full-season numbers are not on it,
so the usual number check already stops them from being used to explain close games.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from app.conversation.clutch import Play, SeasonClutch, Tally
from app.conversation.season_facts import Record, SeasonFacts
from app.conversation.stat_sheet import Line, Sheet, unqualified
from app.core.db import AsyncSessionLocal
from app.core.logging import get_logger
from app.models.game_event import GameEvent
from app.models.player import Player
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

FEW_SHOTS = 20
LISTED = 8
logger = get_logger("knicksiq.conversation")

RULES = """

This question is about closing games. The stats below cover only the clutch: the last five \
minutes or overtime, with the score within five.
- When they ask why, give what teams shoot against us and what we shoot, starting with whichever \
changed more. Use the percentages for teams.
- Compare team rates to team rates only. Don't compare a player's change with the team's. \
A player's makes and attempts show neither defensive assignments nor who handled the ball.
- Compare accuracy, not volume. We have counts, not possessions. They cannot establish even \
that the shot or free throw frequency stayed the same. We can't see fatigue or shot quality.
- Never say it is or isn't luck. This many games can't settle that, so say it could be either.
- Give a player's shots as makes and attempts, like 5 of 12. Never give him a percentage.
- If a player is marked as too few shots, you can give his count but don't call him good or bad, \
hot or cold.
- Being good at the line means making most of them. 10 of 16 is poor.
- You don't have full-season stats here. Don't use them to explain close games.
- Mention the small number of games once at most, and not if you already did."""

LIMITED = """

This question is about closing games. You only have the record in close games below. You can't \
see who took the shots or how anyone shot late. Say so once, and don't guess about players."""

_PAIR = re.compile(r"(?<![\w.])(\d+)(?:[ -](?:of|for)[ -]|/)(\d+)(?![\w]|\.\d)")
_PAST = re.compile(r"\blast (?:season|year)|\ba year ago\b", re.I)
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)(?:%| percent)")
_THEIRS = re.compile(
    r"\b(?:opponents?|opposing|teams|other teams?|against us|on us|defense|defending|stops|"
    r"allow\w*|giving up|gave up|give up|let(?:ting)?)\b",
    re.I,
)
_OURS = re.compile(r"\b(?:we|we're|we've|our|knicks|offense|ours)\b", re.I)
_VERDICT = re.compile(
    r"\b(?:cold|hot|struggl\w*|shaky|chok\w*|reliable|dependable|automatic|money|great|good|bad|"
    r"terrible|awful|brutal|elite|rough|disappear\w*|killer|killing|ice|unreal|perfect(?! \d)|"
    r"awesome|problem|liability|lights out|solid|steady|"
    r"(?:is|was|been|he's|call him) (?:really |very |clearly )?clutch)\b",
    re.I,
)
_LUCK = re.compile(
    r"\b(?:not|isn't|wasn't|more than|beyond|can't be|ain't)(?: \w+){0,2} "
    r"(?:luck|unlucky|noise|bounces|variance|fluke)\b|\bnot (?:luck|noise|bounces|variance)\b|"
    r"\breal (?:change|trend|gap|drop)\b|\btrend is real\b",
    re.I,
)
_BACKWARDS = re.compile(r"\b(?:up|down) from [\d.]+%?(?: of \d+)?(?: \w+){0,2} this season\b", re.I)
_BLAMED = re.compile(
    r"\b(?:defense|stops)\b.*\b(?:shows up|because of|starts with|down to)\b|"
    r"\b(?:bigger|smaller|larger|greater) (?:change|swing|drop|jump) than\b|"
    r"\b(?:has|had|gets?|handles?) the ball (?:late|all along|in the clutch)\b",
    re.I,
)
# Neither tally has a possessions denominator. Stability is a frequency claim too.
_FREQUENCY = re.compile(
    r"\b(?:(?:more|less|as) (?:often|frequently|regularly)|"
    r"(?:attempts|volume|trips|looks|shot rate|workload|frequency) (?:[\w']+ ){0,5}"
    r"(?:down|up|dropped|fell|fallen|dried|risen|rose|stable|steady|same|unchanged|"
    r"similar|there|normal|usual|flat|declined|increased|decreased|didn't|haven't|hasn't)|"
    r"(?:usual|normal|same|steady|similar|fewer|more|less|as many|as much) (?:\w+ ){0,3}"
    r"(?:attempts|shots|looks|trips|free throws|volume|load|rate|frequency)|"
    r"(?:shots|attempts|trips|free throws) per possession)\b",
    re.I,
)
_LINE = re.compile(r"\b(?:line|stripe|free[- ]throws?)\b", re.I)
_FIELD = re.compile(r"\b(?:from the (?:field|floor)|field goals?)\b", re.I)
_PRAISE = re.compile(r"\b(?:fine|held up|holding up|healthy|solid|steady|good|great)\b", re.I)
_CLAUSE = re.compile(r"[,;]| (?:while|and|but|though|whereas) ", re.I)
_WINDOW = re.compile(r"\b(?:last|final) (?:five|5)(?: minutes)?\b|\bwithin (?:five|5)\b", re.I)


def _team_line(season: SeasonClutch, opening: str, when: str) -> Line:
    ours, theirs = season.knicks, season.opponents
    line = (
        f"{opening} {season.won}-{season.lost} in {season.games} games. They hit {ours.rate}% of "
        f"their shots, {ours.made} of {ours.shots}, and {ours.free_made} of {ours.free} at the "
        f"line. Opponents hit {theirs.rate}% of theirs, {theirs.made} of {theirs.shots}, and "
        f"{theirs.free_made} of {theirs.free} at the line."
    )
    if when == "this season" and theirs.points != ours.points:
        behind = theirs.points > ours.points
        high, low = max(theirs.points, ours.points), min(theirs.points, ours.points)
        line += f" They {'were outscored' if behind else 'outscored teams'} {high} to {low}."
    if season.rejected:
        count = "1 game" if season.rejected == 1 else f"{season.rejected} games"
        line += f" {count} {when} have no usable play-by-play and aren't counted."
    values: dict[str, float] = {"games": season.games, "missing": season.rejected}
    for key, tally in (("fg_pct", ours), ("opponent_fg_pct", theirs)):
        if tally.rate is not None:
            values[key] = tally.rate
    if when == "this season":
        values.update(points=ours.points, allowed=theirs.points)
    return Line(line, values, records={"clutch_record": Record(season.won, season.lost)})


def _player_line(tally: Tally | None) -> Line:
    if not tally or not (tally.shots or tally.free):
        return Line("no shots")
    line = f"{tally.made} of {tally.shots} shots, {tally.free_made} of {tally.free} at the line"
    if tally.shots < FEW_SHOTS:
        line += " (too few shots to judge)"
    return Line(
        line,
        {
            "attempts": tally.shots,
            "made": tally.made,
            "free": tally.free,
            "free_made": tally.free_made,
        },
    )


def _bigger_change(now: SeasonClutch, last: SeasonClutch) -> str:
    rates = [t.rate for s in (now, last) for t in (s.knicks, s.opponents)]
    if None in rates:
        return ""
    ours, theirs, our_last, their_last = (float(r or 0) for r in rates)
    offense, defense = ours - our_last, theirs - their_last

    def way(change: float) -> str:
        return "up" if change > 0 else "down"

    first, second = (
        ("what opponents shoot", defense),
        ("what the Knicks shoot", offense),
    )
    if abs(offense) > abs(defense):
        first, second = second, first
    return (
        f"The bigger change from last season is {first[0]}, which is {way(first[1])}. "
        f"{second[0].capitalize().replace('knicks', 'Knicks')} is {way(second[1])} too."
        if (first[1] > 0) == (second[1] > 0)
        else f"The bigger change from last season is {first[0]}, which is {way(first[1])}, while "
        f"{second[0]} is {way(second[1])}."
    )


@dataclass(frozen=True)
class ClutchSheet(Sheet):
    now: SeasonClutch | None = None
    last: SeasonClutch | None = None

    def _shot(self, match: re.Match[str], subjects: Sequence[str]) -> bool:
        """Bind a make/attempt pair to its owner, period of comparison and type of shot."""
        sentence = match.string
        before, after = sentence[: match.start()], sentence[match.end() :]
        left = _CLAUSE.split(before)[-1]
        right = _PAIR.split(_CLAUSE.split(after, maxsplit=1)[0], maxsplit=1)[0]
        past = _PAST.search(left + " " + right) or re.search(
            r"\b(?:after|from|versus|against) $", left, re.I
        )
        season = self.last if past else self.now
        if not season:
            return False
        names = self.named(left)[-1:] or self.named(right)[:1]
        owner = self._owner(left + " " + right, len(left))
        if not names and not owner:
            names = self.named(before)[-1:] or tuple(subjects)
        if names:
            tallies = [season.players[n] for n in names if n in season.players]
        elif owner:
            tallies = [season.opponents if owner == "theirs" else season.knicks]
        else:
            tallies = [season.knicks, season.opponents]
        pair = (int(match[1]), int(match[2]))
        if re.search(r"\bperfect $", left, re.I) and (not pair[0] or pair[0] != pair[1]):
            return False
        label = right if _LINE.search(right) or _FIELD.search(right) else left
        line = _LINE.search(label)
        field = _FIELD.search(label) or (
            not line and re.match(r"\s+(?:clutch )?shots?\b", right, re.I)
        )
        return any(
            (not line and pair == (t.made, t.shots))
            or (not field and pair == (t.free_made, t.free))
            for t in tallies
        )

    @staticmethod
    def _owner(clause: str, at: int) -> str | None:
        """Whose number this is: the team word just before it, or else the first one after."""
        words = [(m.start(), "theirs") for m in _THEIRS.finditer(clause)]
        words += [(m.start(), "ours") for m in _OURS.finditer(clause)]
        before = [w for w in sorted(words) if w[0] < at]
        after = [w for w in sorted(words) if w[0] > at]
        return before[-1][1] if before else after[0][1] if after else None

    def supports(self, sentence: str, subjects: Sequence[str], known: Sequence[str] = ()) -> bool:
        sentence = sentence.replace("\u2212", "-").replace("\u2013", "-").replace("\u2019", "'")
        named = self.named(sentence)
        people = named or tuple(subjects)
        if any(not self._shot(m, subjects) for m in _PAIR.finditer(sentence)):
            return False
        if not self._percents(sentence, bool(named)) or not self._fair(sentence, people, named):
            return False
        rest = _WINDOW.sub(" ", _PAIR.sub(" ", sentence))
        return super().supports(rest, subjects, known)

    def _percents(self, sentence: str, player: bool) -> bool:
        """A percentage belongs to the team it was measured for, and never to one player."""
        for match in _PERCENT.finditer(sentence):
            owner = self._owner(sentence, match.start())
            if not owner:
                return not player
            said = float(match[1])
            for season in (self.now, self.last):
                if not season:
                    continue
                ours, theirs = season.knicks.rate, season.opponents.rate
                mine, other = (theirs, ours) if owner == "theirs" else (ours, theirs)
                near = 0.05 if "." in match[1] else 0.5
                if mine is None or other is None:
                    continue
                if abs(said - other) <= near and abs(said - mine) > near:
                    return False
        return True

    def _fair(self, sentence: str, people: Sequence[str], named: Sequence[str]) -> bool:
        """Nothing these few games can't show: luck, who fails on defense, or a rare shooter."""
        if _LUCK.search(sentence) or _BACKWARDS.search(sentence):
            return False
        if (named and unqualified(sentence, _BLAMED)) or unqualified(sentence, _FREQUENCY):
            return False
        if _LINE.search(sentence) and unqualified(sentence, _PRAISE) and self._line_fell(people):
            return False
        if not self.now or not _VERDICT.search(sentence):
            return True
        antecedent = tuple(people[:1]) if not named else ()
        for clause in _CLAUSE.split(sentence):
            who = self.named(clause)
            if who:
                antecedent = who[-1:]
            elif re.search(r"\b(?:he|he's|him|his)\b", clause, re.I):
                who = antecedent
            if not who or not unqualified(clause, _VERDICT):
                continue
            for name in who:
                tally = self.now.players.get(name)
                if not tally or tally.shots < FEW_SHOTS:
                    return False
        return True

    def _line_fell(self, people: Sequence[str]) -> bool:
        if not self.now or not self.last:
            return False
        now, last = self.now.knicks, self.last.knicks
        if people and people[0] in self.now.players:
            now = self.now.players[people[0]]
            last = self.last.players.get(people[0], last)
        return now.free_made * last.free < last.free_made * now.free

    def value(self, name: str, stat: str, season: str) -> float | None:
        source = self.last if season == "last" else self.now
        tally = source.players.get(name) if source and season != "change" else None
        return float(tally.points) if tally and stat == "points" else None

    def qualification(self) -> str:
        if not self.now:
            return "I can check the final margin, but not what happened down the stretch."
        games = self.now.games
        sample = "one game" if games == 1 else f"{games} games"
        return (
            f"That's based on {sample} in the clutch. The results are real, "
            "but they don't tell us who was at fault."
        )

    def fallback(self, subjects: Sequence[str]) -> str:
        if not self.now:
            return super().fallback(subjects)
        now, last = self.now, self.last
        if len(subjects) == 1:
            name = subjects[0]
            tally = now.players.get(name)
            if not tally or not (tally.shots or tally.free):
                return f"I don't have any recorded clutch shots for {name} this season."
            makes = []
            if tally.shots:
                makes.append(f"{tally.made} of {tally.shots} from the field")
            if tally.free:
                makes.append(f"{tally.free_made} of {tally.free} at the line")
            reply = f"{name} in the clutch this season: {' and '.join(makes)}."
            if tally.shots < FEW_SHOTS:
                reply += " That's too few shots to judge him."
            return reply
        reply = f"We're {now.won}-{now.lost} in the clutch this season"
        reply += f", after going {last.won}-{last.lost} last season. " if last else ". "
        return reply + (
            f"In those spots we've made {now.knicks.made} of {now.knicks.shots} shots, and teams "
            f"have made {now.opponents.made} of {now.opponents.shots} against us."
        )


async def _season(db: AsyncSession, facts: SeasonFacts) -> SeasonClutch:
    ids = [game.id for game in facts.games]
    e = GameEvent
    entering = {
        game: (home, away)
        for game, home, away in (
            await db.execute(
                select(e.game_id, func.max(e.home_score), func.max(e.away_score))
                .where(e.game_id.in_(ids), e.period < 4)
                .group_by(e.game_id)
            )
        ).tuples()
    }
    rows = await db.execute(
        select(
            e.game_id,
            e.period,
            e.clock,
            e.team_id,
            Player.full_name,
            e.event_type,
            e.shot_type,
            e.description,
            e.home_score,
            e.away_score,
        )
        .outerjoin(Player, Player.id == e.player_id)
        .where(e.game_id.in_(ids), e.period >= 4)
        .order_by(e.game_id, e.sequence)
    )
    plays: dict[int, list[Play]] = {
        game: [Play(3, "0:00", None, None, "period_end", None, "", home, away)]
        for game, (home, away) in entering.items()
    }
    for row in rows.tuples():
        plays.setdefault(row[0], []).append(Play._make(row[1:]))
    season = SeasonClutch()
    for game in facts.games:
        season.add(plays.get(game.id, []), (game.home_score, game.away_score), game.home)
    return season


# A release never changes once it is published, so each one is only read once.
_read: dict[tuple[int, str, datetime | None], SeasonClutch] = {}


_loading = asyncio.Lock()


async def _seasons(facts: tuple[SeasonFacts, ...]) -> list[SeasonClutch]:
    keys = [(s.release_id, s.version, s.roster_revision) for s in facts]
    async with _loading:
        for old in set(_read) - set(keys):
            del _read[old]
        for key, season in zip(keys, facts, strict=True):
            if key not in _read:
                async with AsyncSessionLocal() as db:
                    _read[key] = await _season(db, season)
        return [_read[key] for key in keys]


def _limited(sheet: Sheet) -> Sheet:
    def close(line: Line, opening: str) -> Line:
        if record := line.records.get("close_record"):
            return Line(
                f"{opening} the Knicks are {record} in games decided by five or fewer.",
                records={"close_record": record},
            )
        return Line()

    team = (close(sheet.team[0], "This season"), close(sheet.team[1], "Last season"))
    return Sheet(team, Line(), {}, rules=LIMITED, seasons=sheet.seasons)


async def clutch_sheet(sheet: Sheet) -> Sheet:
    """Clutch stats, or only the close-game record when the plays can't be read."""
    try:
        seasons = await _seasons(sheet.seasons)
    except SQLAlchemyError as exc:
        logger.warning("conversation.clutch_unavailable", error_type=type(exc).__name__)
        seasons = []
    if not seasons or not seasons[0].games or not seasons[0].opponents.shots:
        return _limited(sheet)
    now = seasons[0]
    last = seasons[1] if len(seasons) > 1 and seasons[1].games else None
    team = _team_line(now, "This season in the clutch the Knicks are", "this season")
    before = (
        _team_line(last, "Last season in the clutch they finished", "last season")
        if last
        else Line()
    )
    names = sorted(now.players, key=lambda name: -now.players[name].shots)
    # Everyone on the season sheet stays known, so a claim about a player with no shots is caught.
    everyone = dict.fromkeys([*names, *sheet.players])
    players = {
        name: (
            _player_line(now.players.get(name)),
            _player_line(last.players.get(name)) if last else Line(),
        )
        for name in everyone
    }
    return ClutchSheet(
        team=(team, before),
        league=Line(_bigger_change(now, last) if last else ""),
        players=players,
        listed=tuple(names[:LISTED]),
        rules=RULES,
        seasons=sheet.seasons,
        now=now,
        last=last,
    )
