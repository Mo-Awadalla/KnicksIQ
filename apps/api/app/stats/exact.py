"""Whole answers about one game's course, written by code so no name or count can slip.

The plan says what he wants and over which stretch. Anything the plays can't settle returns
nothing, and the question goes to the writer instead.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import groupby

from app.services.player_identity import mentions
from app.stats.course import Course, Score, clock, credit, period, size, streaks
from app.stats.expressions import Row
from app.stats.plan import Exact

RUN = 8
MOST_RUNS = 3
MOST_ITEMS = 6
MOST_NAMES = 4
# Down this much, a team is chasing, and "how close did they get" starts to mean something.
CHASING = 10
_COUNTS = ("", "one", "two", "three")
_TIMES = ("never", "once", "twice", "three times", "four times", "five times", "six times")


def _listed(items: Sequence[str]) -> str:
    return " and ".join(filter(None, [", ".join(items[:-1]), *items[-1:]]))


def _seconds(text: str) -> int:
    minutes, seconds = text.split(":")
    return 60 * int(minutes) + int(seconds)


@dataclass
class _Stretch:
    """The part of the game he asked about."""

    course: Course
    scores: list[Score]
    plays: Sequence[Row]
    # How it reads in a sentence: "in the 4th".
    said: str
    # The score when it began.
    start: tuple[int, int]

    @property
    def end(self) -> tuple[int, int]:
        return (self.scores[-1].us, self.scores[-1].them) if self.scores else self.start

    def team(self, ours: bool) -> str:
        return "Knicks" if ours else self.course.other

    def at(self, us: int, them: int) -> str:
        if us == them:
            return f"{us}-{them}"
        return f"{max(us, them)}-{min(us, them)} {self.team(us > them)}"


def _a(shot: str) -> str:
    return f"{'an' if re.match(r'8|11|18', shot) else 'a'} {shot}"


def _when(score: Score) -> str:
    return f"{clock(score.clock)} left in {period(score.quarter)}"


def _by(score: Score) -> str:
    """Who scored it and how, short enough for a list."""
    if not score.scorer:
        return "scorer not logged"
    shot = re.sub(r"^\d+-foot | off an? .*$", "", score.shot)
    return f"{score.scorer} {'at the rim' if shot == 'shot at the rim' else shot}"


def _reached(scores: Sequence[Score], text: str) -> int | None:
    """Where the game first stood at that score, whichever side he named first."""
    left, right = map(int, text.split("-"))
    wanted = {(left, right), (right, left)}
    return next((i for i, s in enumerate(scores) if (s.us, s.them) in wanted), None)


def _stretch(course: Course, ask: Exact) -> _Stretch | None:
    scores, plays = course.scores, course.plays
    played = {score.quarter for score in scores}
    if not set(ask.quarters) <= played:
        return None
    if (ask.after or ask.before) and not ask.quarters:
        ask = ask.model_copy(update={"quarters": (scores[-1].quarter,)})
    first, last = 0, len(scores)
    said = "in the game"
    if ask.quarters:
        said = "in " + _listed([period(quarter) for quarter in sorted(ask.quarters)])
        scores = [score for score in scores if score.quarter in ask.quarters]
        plays = [play for play in plays if play["quarter"] in ask.quarters]
    if ask.after or ask.before:
        if len(ask.quarters) != 1:
            return None
        high = _seconds(ask.after) if ask.after else 720
        low = _seconds(ask.before) if ask.before else 0
        scores = [score for score in scores if low <= score.clock <= high]
        plays = [play for play in plays if low <= (play["clock"] or 0) <= high]
        where = period(ask.quarters[0])
        if low:
            said = f"from {clock(high)} to {clock(low)} left in {where}"
        elif high == 60:
            said = f"in the last minute of {where}"
        else:
            said = f"in the last {clock(high) if high > 60 else f'{high} seconds'} of {where}"
    if ask.after_score or ask.before_score:
        whole = course.scores
        if ask.after_score:
            if (at := _reached(whole, ask.after_score)) is None:
                return None
            first = at + 1
        if ask.before_score:
            if (at := _reached(whole, ask.before_score)) is None or at < first:
                return None
            last = at + 1
        kept = {(score.us, score.them) for score in whole[first:last]}
        scores = [score for score in scores if (score.us, score.them) in kept]
        begin = (whole[first - 1].us, whole[first - 1].them) if first else (0, 0)
        end = (whole[last - 1].us, whole[last - 1].them)
        plays = [play for play in plays if _within((play["us"], play["them"]), begin, end)]
    if scores:
        start = scores[0].before
    elif plays:
        start = (plays[0]["us"], plays[0]["them"])
    else:
        return None
    if first:
        said = f"after it was {ask.after_score}"
    elif ask.before_score:
        said = f"before it was {ask.before_score}"
    return _Stretch(course, scores, plays, said, start)


def _within(score: tuple[int, int], begin: tuple[int, int], end: tuple[int, int]) -> bool:
    return sum(begin) <= sum(score) <= sum(end)


def _run(stretch: _Stretch, ask: Exact) -> str:
    # A run that started here counts whole, even when it ended in the next quarter.
    begun = {(score.us, score.them) for score in stretch.scores}
    every = [
        run
        for run in streaks(stretch.course.scores)
        if (run[0].us, run[0].them) in begun and len(run) > 1
    ]
    runs = [run for run in every if ask.team != ("them" if run[0].ours else "us")]
    text = ""
    if ask.points and not any(size(run) == ask.points for run in runs):
        runs = runs if any(size(run) > ask.points for run in runs) else every
        if not any(size(run) >= ask.points for run in every):
            # He remembers a run that wasn't there. Say so, and give the longest there was.
            text = f"Nobody scored {ask.points} straight {stretch.said}. "
        if not any(size(run) == ask.points for run in runs):
            ask = ask.model_copy(update={"points": None, "which": "biggest"})
    if ask.points:
        runs = [run for run in runs if size(run) == ask.points]
    elif ask.which == "biggest":
        best = max(map(size, runs), default=0)
        runs = [run for run in runs if size(run) == best]
    else:
        # Anything shorter isn't what a fan calls a run.
        runs = [run for run in runs if size(run) >= RUN]
        runs = runs[:1] if ask.which == "first" else runs[-1:] if ask.which == "last" else runs
    if not runs or len(runs) > MOST_RUNS:
        return ""
    return text + " ".join(_told_run(stretch, run) for run in runs)


def _told_run(stretch: _Stretch, run: Sequence[Score]) -> str:
    first, last, total = run[0], run[-1], size(run)
    named = credit(run, first.ours)
    span = f"from {_when(first)} to {_when(last)}"
    if first.quarter == last.quarter:
        span = f"from {clock(first.clock)} to {_when(last)}"
    text = (
        f"The {stretch.team(first.ours)} scored {total} straight {span}, going from "
        f"{stretch.at(*first.before)} to {stretch.at(last.us, last.them)}."
    )
    alone = len(named) == 1 and named[0][1] == total
    text += f" {named[0][0]} scored all {total}." if alone else f" {_shares(run, first.ours)}."
    if first.scorer and last.scorer:
        opened = f"{'He' if alone else first.scorer} started it with {_a(first.shot)}"
        closer = "" if first.scorer == last.scorer else f"{last.scorer} "
        text += f" {opened} and {closer}finished it with {_a(last.shot)}."
    return text


def _shares(scores: Sequence[Score], ours: bool) -> str:
    """Who had how many of a run's points."""
    split = _split(scores, ours)
    return re.sub(r"^(\D+) (\d+)", r"\1 had \2 of them", split, count=1)


def _split(scores: Sequence[Score], ours: bool) -> str:
    """Every scorer with his points, and any the feed didn't credit."""
    credited = credit(scores, ours)
    named = [f"{name} {total}" for name, total in credited[:MOST_NAMES]]
    if rest := sum(total for _, total in credited[MOST_NAMES:]):
        named.append(f"everyone else {rest}")
    missing = sum(s.points for s in scores if s.ours is ours and not s.scorer)
    if missing:
        named.append(f"{missing} points not credited to a player")
    return _listed(named)


def _settled(course: Course) -> Score | None:
    """The basket after which the winner was never caught."""
    won = course.scores[-1].margin > 0
    decided = None
    for score in reversed(course.scores):
        if score.margin == 0 or (score.margin > 0) is not won:
            break
        decided = score
    return decided


def _ties(stretch: _Stretch, ask: Exact) -> str:
    ties = [s for s in stretch.scores if s.margin == 0]
    if ask.team:
        ties = [s for s in ties if s.ours is (ask.team == "us")]
    who = f"The {stretch.team(ask.team == 'us')} tied it" if ask.team else "It was tied"
    if not ties:
        never = "never tied it" if ask.team else "was never tied"
        subject = f"The {stretch.team(ask.team == 'us')}" if ask.team else "It"
        return f"{subject} {never} {stretch.said}."
    if len(ties) > MOST_ITEMS:
        return f"{who} {len(ties)} times {stretch.said}."
    each = [f"{s.us}-{s.them} with {_when(s)} ({_by(s)})" for s in ties]
    if len({s.quarter for s in ties}) == 1:
        each = [f"{s.us}-{s.them} with {clock(s.clock)} left ({_by(s)})" for s in ties]
    count = _TIMES[len(ties)] if len(ties) < len(_TIMES) else f"{len(ties)} times"
    text = f"{who} {count} {stretch.said}: {_listed(each)}."
    scores = stretch.course.scores
    after = scores.index(ties[-1]) + 1
    if after < len(scores):
        broke = scores[after]
        text += f" {broke.scorer or 'The ' + stretch.team(broke.ours)} broke the last tie"
        text += f" with {_a(broke.shot)}" if broke.scorer else ""
        same = broke.quarter == ties[-1].quarter
        text += f" with {f'{clock(broke.clock)} left' if same else _when(broke)}"
        text += f", {stretch.at(broke.us, broke.them)}"
        settled = _settled(stretch.course)
        text += ", and it was never tied again" if settled == broke else ""
        text += "."
    return text


def _leads(stretch: _Stretch, ask: Exact) -> str:
    """Each time a team went in front, and when the lead stuck."""
    taken, leader = [], 0
    kept = {(score.us, score.them) for score in stretch.scores}
    for score in stretch.course.scores:
        side = (score.margin > 0) - (score.margin < 0)
        if side and side != leader:
            if (score.us, score.them) in kept and ask.team != ("them" if side > 0 else "us"):
                taken.append(score)
            leader = side
    who = f"The {stretch.team(ask.team != 'them')}" if ask.team else "The lead"
    if not taken:
        never = "never took the lead" if ask.team else "never changed hands"
        text = f"{who} {never} {stretch.said}."
    elif len(taken) > MOST_ITEMS:
        verb = "took the lead" if ask.team else "changed hands"
        text = f"{who} {verb} {len(taken)} times {stretch.said}."
    else:
        verb = "took the lead" if ask.team else "changed hands"
        count = _TIMES[len(taken)] if len(taken) < len(_TIMES) else f"{len(taken)} times"
        each = [f"{stretch.at(s.us, s.them)} with {_when(s)} ({_by(s)})" for s in taken]
        text = f"{who} {verb} {count} {stretch.said}: {_listed(each)}."
    settled = _settled(stretch.course)
    if settled and [settled] == taken[-1:] and len(taken) <= MOST_ITEMS:
        text += (
            " That lead held to the end." if len(taken) == 1 else " The last one held to the end."
        )
    elif settled:
        won = stretch.team(settled.ours)
        text += f" The {won} went ahead for good with {_when(settled)}: {_by(settled)}, "
        text += f"{stretch.at(settled.us, settled.them)}."
    return text


def _closest(stretch: _Stretch, ask: Exact) -> str:
    """How near the trailing team came, and what the other team did next."""
    ours = ask.team != "them"
    sign = 1 if ours else -1
    chased = [i for i, s in enumerate(stretch.scores) if -sign * s.margin >= CHASING]
    scores = stretch.scores[chased[0] :] if chased else stretch.scores
    near = max(scores, key=lambda s: sign * s.margin, default=None)
    if near is None:
        return ""
    gap = -sign * near.margin
    team = f"The {stretch.team(ours)}"
    if chased:
        team = f"Once they were down {CHASING}, the {stretch.team(ours)}"
    if gap < 0:
        return (
            f"{team} got all the way in front {stretch.said}: {stretch.at(near.us, near.them)} "
            f"with {_when(near)} ({_by(near)})."
        )
    got = "drew level" if gap == 0 else f"got within {gap}"
    text = (
        f"{team} {got} {stretch.said}, {stretch.at(near.us, near.them)} with {_when(near)} "
        f"({_by(near)}){', and no closer' if gap else ''}."
    )
    later = stretch.course.scores[stretch.course.scores.index(near) + 1 :]
    answer = streaks(later)[0] if later else []
    if answer and answer[0].ours is not ours:
        text += f" The {stretch.team(not ours)} answered with {size(answer)} straight"
        now = stretch.at(answer[-1].us, answer[-1].them)
        text += f" ({_split(answer, not ours)}) to make it {now}."
    return text


def _biggest(stretch: _Stretch, ask: Exact) -> str:
    ours = ask.team != "them"
    sign = 1 if ours else -1
    peak = max(stretch.scores, key=lambda s: sign * s.margin, default=None)
    if peak is None:
        return ""
    if sign * peak.margin <= 0:
        return f"The {stretch.team(ours)} never led {stretch.said}."
    return (
        f"The {stretch.team(ours)}' biggest lead {stretch.said} was {abs(peak.margin)}, "
        f"{stretch.at(peak.us, peak.them)} with {_when(peak)} ({_by(peak)})."
    )


def _free_throws(stretch: _Stretch, ask: Exact) -> str:
    shot = [play for play in stretch.plays if play["kind"] == "free_throw"]
    where = stretch.said[0].upper() + stretch.said[1:]
    lines = []
    for ours in (True, False):
        if ask.team == ("them" if ours else "us"):
            continue
        tries = [play for play in shot if (play["team"] == "NYK") is ours]
        if tries:
            made = sum(bool(play["made"]) for play in tries)
            line = f"the {stretch.team(ours)} went {made} of {len(tries)} at the line"
            missed = Counter(
                play["player"] or "an unnamed player" for play in tries if not play["made"]
            )
            misses = [
                f"{name} missed {_COUNTS[n] if n < len(_COUNTS) else n}"
                for name, n in missed.items()
            ]
            lines.append(line + (f" ({_listed(misses)})" if misses else ""))
        else:
            lines.append(f"the {stretch.team(ours)} didn't shoot any")
    if not shot and not ask.team:
        return f"{where}, neither team shot a free throw."
    return f"{where}, {_listed(lines)}."


def _scorers(stretch: _Stretch, ask: Exact) -> str:
    if not stretch.scores:
        return ""
    (us, them), (us_end, them_end) = stretch.start, stretch.end
    ours, theirs = us_end - us, them_end - them
    if ask.after_score:
        at = stretch.course.scores[stretch.course.scores.index(stretch.scores[0]) - 1]
        end = "to the end"
        if ask.before_score or stretch.scores[-1] != stretch.course.scores[-1]:
            end = f"to {stretch.at(us_end, them_end)}"
        lead = f"From {stretch.at(us, them)} with {_when(at)} {end}"
    else:
        lead = stretch.said[0].upper() + stretch.said[1:]
    if ours >= theirs:
        text = f"{lead}, the Knicks outscored the {stretch.course.other} {ours}-{theirs}."
    else:
        text = f"{lead}, the {stretch.course.other} outscored the Knicks {theirs}-{ours}."
    if ours == theirs:
        text = f"{lead}, both teams scored {ours}."
    for side in (True, False):
        if ask.team != ("them" if side else "us") and any(s.ours is side for s in stretch.scores):
            text += f" For the {stretch.team(side)}: {_split(stretch.scores, side)}."
    return text


def _shots(stretch: _Stretch, ask: Exact, player: str | None) -> str:
    """Every basket of one player or team here, with what he missed."""
    if not player and not ask.team:
        return ""
    made = [
        s
        for s in stretch.scores
        if (s.scorer == player if player else s.ours is (ask.team == "us"))
        and (not ask.threes or "three" in s.shot)
    ]
    who = player or f"The {stretch.team(ask.team == 'us')}"
    kind = "threes" if ask.threes else "shots"
    tries = [
        play
        for play in stretch.plays
        if play["kind"] == "shot"
        and (play["player"] == player if player else (play["team"] == "NYK") is (ask.team == "us"))
        and (play["three"] or not ask.threes)
    ]
    if not made:
        return f"{who} went 0 of {len(tries)} on {kind} {stretch.said}." if tries else ""
    hit = sum(bool(play["made"]) for play in tries)
    total = f"scored {size(made)}" if not ask.threes else f"hit {len(made)} threes"
    text = f"{who} {total} {stretch.said}, {hit} of {len(tries)} on {kind}"
    baskets = _baskets(made, named=not player)
    return f"{text}." if len(baskets) > MOST_ITEMS else f"{text}: {_listed(baskets)}."


def _baskets(made: Sequence[Score], named: bool) -> list[str]:
    """Each basket and when, with one trip to the line as one item."""
    one_quarter = len({score.quarter for score in made}) == 1
    lines = []
    for (scorer, shot, quarter, seconds), group in groupby(
        made, key=lambda s: (s.scorer, s.shot, s.quarter, s.clock)
    ):
        count = len(list(group))
        what = f"{_COUNTS[count]} {shot}s" if count > 1 else shot or "basket"
        when = clock(seconds) + ("" if one_quarter else f" left in {period(quarter)}")
        lines.append(f"{f'{scorer or "scorer not logged"}, ' if named else ''}{what} at {when}")
    return lines


def _player(course: Course, name: str) -> str | None:
    pool = sorted({play["player"] for play in course.plays if play["player"]})
    named = {choice for found in mentions(pool, name) for choice in found.choices}
    return named.pop() if len(named) == 1 else None


def exact(course: Course, asks: Sequence[Exact]) -> str:
    """Every answer he asked for, or nothing when the plays can't settle one of them."""
    if not asks or not course.scores:
        return ""
    answers = []
    for ask in asks:
        stretch = _stretch(course, ask)
        player = _player(course, ask.player) if ask.player else None
        if stretch is None or (ask.player and not player):
            return ""
        match ask.about:
            case "shots":
                answer = _shots(stretch, ask, player)
            case "scorers":
                answer = _shots(stretch, ask, player) if player else _scorers(stretch, ask)
            case "run":
                answer = _run(stretch, ask)
            case "ties":
                answer = _ties(stretch, ask)
            case "leads":
                answer = _leads(stretch, ask)
            case "closest":
                answer = _closest(stretch, ask)
            case "biggest":
                answer = _biggest(stretch, ask)
            case "free_throws":
                answer = _free_throws(stretch, ask)
        if not answer:
            return ""
        answers.append(answer)
    return " ".join(answers)
