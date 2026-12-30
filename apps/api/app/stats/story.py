"""The true shape of one game, worked out from its plays, for the writer to tell in words."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from itertools import pairwise

from app.stats.archive import Archive
from app.stats.course import (
    REGULATION,
    Course,
    Score,
    clock,
    credit,
    period,
    size,
    streaks,
)
from app.stats.expressions import Row
from app.stats.facts import show

MAX_SWINGS = 7
FIRST_SWING = 7
FINISH_SECONDS = 180
TOP = 4
RUN = 8
# A game within two shots in its last minute is also told by what missed.
TWO_SHOTS = 6
LAST_MINUTE = 60


def _time(at: Score) -> str:
    return f"{clock(at.clock)} left in {period(at.quarter)}"


def _credit(scores: Iterable[Score], ours: bool, top: int = TOP) -> str:
    return ", ".join(f"{name} {total}" for name, total in credit(scores, ours)[:top])


class _Teller:
    def __init__(self, game: Row, scores: Sequence[Score]):
        self.game, self.scores = game, scores
        self.other = show(game["opponent"])

    def at(self, us: int, them: int) -> str:
        """The leader's score first and named, so nobody can read it backwards."""
        if us == them:
            return f"tied {us}-{them}"
        return f"Knicks up {us}-{them}" if us > them else f"{self.other} up {them}-{us}"

    def quarters(self) -> Iterator[str]:
        us = them = 0
        for quarter in sorted({score.quarter for score in self.scores}):
            last = [score for score in self.scores if score.quarter == quarter][-1]
            won = self.at(last.us - us, last.them - them).replace(" up ", " won it ")
            yield f"{period(quarter)}: {won}, {self.at(last.us, last.them)} at the end of it"
            us, them = last.us, last.them

    def swings(self) -> list[str]:
        """Where the margin turned round, keeping only the biggest turns."""
        least = FIRST_SWING
        while len(turns := self._turns(least)) > MAX_SWINGS + 1:
            least += 1
        lines = []
        for start, end in pairwise(turns):
            ours, theirs = end.us - start.us, end.them - start.them
            who = f"Knicks outscored them {ours}-{theirs}"
            if theirs > ours:
                who = f"{self.other} outscored the Knicks {theirs}-{ours}"
            begin = "the start" if start.points == 0 else _time(start)
            lines.append(
                f"{who} from {begin} ({self.at(start.us, start.them)}) "
                f"to {_time(end)} ({self.at(end.us, end.them)}), "
                f"scored by {_credit(self._between(start, end), ours >= theirs, 3)}"
            )
        return lines

    def _between(self, start: Score, end: Score) -> list[Score]:
        """Everything scored after one point of the game, up to another."""
        after = start.us + start.them
        return [s for s in self.scores if after < s.us + s.them <= end.us + end.them]

    def scorers(self) -> Iterator[str]:
        for quarter in sorted({score.quarter for score in self.scores}):
            scores = [score for score in self.scores if score.quarter == quarter]
            yield (
                f"{period(quarter)}: Knicks {_credit(scores, True) or 'nobody'}; "
                f"{self.other} {_credit(scores, False) or 'nobody'}"
            )

    def exchanges(self) -> str:
        """Each tie and change of lead from the 4th on."""
        lines, leader = [], 0
        for score in self.scores:
            now = (score.margin > 0) - (score.margin < 0)
            if score.quarter >= REGULATION and now != leader:
                lines.append(f"{_time(score)} {self.at(score.us, score.them)}, {score.how}")
            leader = now
        return "; ".join(lines) or "none, the same team led throughout"

    def _turns(self, least: int) -> list[Score]:
        turns = [Score(1, 720, 0, 0, True, 0)]
        best = turns[0]
        rising: bool | None = None
        for score in self.scores:
            if rising is None:
                if abs(score.margin) >= least:
                    rising, best = score.margin > 0, score
            elif (score.margin >= best.margin) if rising else (score.margin <= best.margin):
                best = score
            elif abs(score.margin - best.margin) >= least:
                turns.append(best)
                rising, best = not rising, score
        turns.append(best)
        if self.scores[-1] != best:
            turns.append(self.scores[-1])
        return turns

    def runs(self) -> str:
        """Every stretch of unanswered points worth mentioning, in order."""
        sized = [(size(streak), streak) for streak in streaks(self.scores)]
        # Each team's longest always counts, however short.
        longest = {
            ours: max(n for n, run in sized if run[0].ours is ours) for ours in (True, False)
        }
        return "; ".join(
            self._run(points, streak)
            for points, streak in sized
            if points >= min(RUN, longest[streak[0].ours])
        )

    def _run(self, points: int, streak: Sequence[Score]) -> str:
        first, last = streak[0], streak[-1]
        name = "Knicks" if first.ours else self.other
        return (
            f"{name} {points} straight ({points}-0), from {_time(first)} "
            f"({self.at(*first.before)} before it) "
            f"to {_time(last)} ({self.at(last.us, last.them)}), "
            f"scored by {_credit(streak, first.ours)}"
        )

    def extremes(self) -> list[str]:
        high = max(self.scores, key=lambda s: s.margin)
        low = min(self.scores, key=lambda s: s.margin)
        lines = ["The Knicks never led"] if high.margin <= 0 else []
        if high.margin > 0:
            lines.append(
                f"Biggest Knicks lead: {high.margin} ({high.us}-{high.them}), {_time(high)}"
            )
        if low.margin >= 0:
            lines.append("The Knicks never trailed")
        else:
            lines.append(
                f"Biggest Knicks deficit: {-low.margin} ({low.us}-{low.them}), {_time(low)}"
            )
        return lines

    def last_turn(self) -> str:
        """The basket after which the winner was never caught."""
        won = self.scores[-1].margin > 0
        decided = self.scores[-1]
        for score in reversed(self.scores):
            if score.margin == 0 or (score.margin > 0) is not won:
                break
            decided = score
        level = [score for score in self.scores if score.margin == 0]
        tie = ""
        if level:
            tie = f"Last tie: {self.at(level[-1].us, level[-1].them)}, {_time(level[-1])}. "
        name = "Knicks" if won else self.other
        return (
            f"{tie}{name} led for good from {_time(decided)}: {decided.how} "
            f"({self.at(decided.us, decided.them)})"
        )

    def plays(self, scores: Sequence[Score]) -> list[str]:
        return [
            f"{_time(s)}: {'Knicks' if s.ours else self.other}, {s.how}. {self.at(s.us, s.them)}"
            for s in scores
        ]


def _wanted(part: str, scores: Sequence[Score]) -> tuple[str, list[Score]]:
    if part == "ot":
        return "Every score in overtime", [s for s in scores if s.quarter > REGULATION]
    if part[:1] == "q":
        quarter = int(part[1])
        return f"Every score in {period(quarter)}", [s for s in scores if s.quarter == quarter]
    # An overtime game had a finish in regulation too.
    late = [s for s in scores if s.quarter >= REGULATION and s.clock <= FINISH_SECONDS]
    return "Every score in the last three minutes of the 4th and any overtime", late


def _last_minute(plays: Sequence[Row], other: str) -> list[str]:
    """Every shot, free throw and turnover of a close last minute, makes and misses."""
    last = plays[-1]["quarter"]
    lines = []
    us = them = 0
    for play in plays:
        us, them = max(us, play["us"] or 0), max(them, play["them"] or 0)
        if play["quarter"] != last or (play["clock"] or 0) > LAST_MINUTE:
            continue
        if play["kind"] in {"shot", "free_throw", "turnover"}:
            minutes, seconds = divmod(int(play["clock"] or 0), 60)
            team = "Knicks" if play["team"] == "NYK" else other
            lines.append((abs(us - them), f"{minutes}:{seconds:02d} {team}, {play['text']}"))
    close = lines and min(margin for margin, _ in lines) <= TWO_SHOTS
    return [line for _, line in lines] if close else []


def _box(archive: Archive, game: Row, side: str, top: int) -> str:
    rows = [
        row
        for row in archive.rows("player_games", game["season"], game["phase"], side)
        if row["date"] == game["date"]
    ]
    rows = sorted(rows, key=lambda row: -(row["points"] or 0))[:top]
    return ", ".join(
        f"{r['player']} {r['points']} points, {r['rebounds']} rebounds, {r['assists']} assists"
        for r in rows
    )


def story(archive: Archive, course: Course) -> str:
    """An account of the game, with everything the writer may say about how it went."""
    game, other, met, plays = course.game, course.other, course.met, course.plays
    place = "at home" if game["home"] else "away"
    head = f"The game: {show(game['date'])}, {place} against the {other}"
    if game["phase"] == "playoffs":
        head += f", playoff round {game['round']}, game {game['series_game']}"
    elif len(met) > 1:
        rest = ", ".join(show(g["date"]) for g in met if g is not game)
        head += f". Meeting {met.index(game) + 1} of {len(met)} that season so far, others {rest}"
    winner = _Teller(game, ()).at(game["points"], game["opp_points"]).replace(" up ", " won ")
    lines = [head, f"Final: {winner}", f"Knicks leaders: {_box(archive, game, 'NYK', TOP)}"]
    lines.append(f"{other} leaders: {_box(archive, game, 'opponents', 2)}")
    scores = course.scores
    if not scores:
        lines.append(
            "This game has no play-by-play or quarter scores, so its runs, leads and turning "
            "points can't be known. Say that, and don't describe how it unfolded"
        )
        return "\n".join(lines)
    teller = _Teller(game, scores)
    ties = sum(score.margin == 0 for score in scores)
    lines += [
        "Points by quarter: " + "; ".join(teller.quarters()),
        "How the margin moved: " + "; then ".join(teller.swings()),
        ". ".join(teller.extremes()) + f". Lead changes {game['lead_changes']}, ties {ties}",
        f"All runs of {RUN} or more unanswered points, and each team's longest: {teller.runs()}",
        teller.last_turn(),
        f"Ties and lead changes from the 4th on: {teller.exchanges()}",
        "Top scorers by quarter: " + ". ".join(teller.scorers()),
    ]
    title, chosen = _wanted(course.part, scores)
    if course.part != "game" or abs(scores[-1].margin) <= 10 or scores[-1].quarter > REGULATION:
        lines.append(f"{title}:\n" + "\n".join(teller.plays(chosen)))
    if finish := _last_minute(plays, other):
        lines.append("Every shot, free throw and turnover of the last minute: " + "; ".join(finish))
    return "\n".join(lines)
