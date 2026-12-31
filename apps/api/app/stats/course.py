"""One game's plays, turned into the scores that shaped it."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from app.stats.archive import Archive
from app.stats.expressions import Row
from app.stats.facts import quarter_name, show
from app.stats.plan import Plan, Result, dump

REGULATION = 4
# Columns that sum up how a game went in one number.
_FLOW = re.compile(r"\b(?:opp_)?run\b|\blargest_|\blead_(?:changes|q\d|half)\b")


@dataclass(frozen=True)
class Score:
    """One change of the scoreboard."""

    quarter: int
    clock: float
    us: int
    them: int
    ours: bool
    points: int
    # Nobody, when the feed moved the score on another row.
    scorer: str = ""
    shot: str = ""

    @property
    def margin(self) -> int:
        return self.us - self.them

    @property
    def before(self) -> tuple[int, int]:
        """The score it changed."""
        return (
            self.us - (self.points if self.ours else 0),
            self.them - (0 if self.ours else self.points),
        )

    @property
    def how(self) -> str:
        return f"{self.scorer} {self.shot}" if self.scorer else "scorer not logged"


def period(quarter: int) -> str:
    return f"the {quarter_name(quarter)}" if quarter <= REGULATION else quarter_name(quarter)


def clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def _an(name: str) -> str:
    return f"{'an' if name[0] in 'AEIO' else 'a'} {name}"


def _shot(play: Row) -> str:
    if play["kind"] == "free_throw":
        return "free throw"
    if play["at_rim"]:
        shot = "shot at the rim"
    else:
        shot = "three" if play["three"] else "two"
        shot = f"{int(play['distance'])}-foot {shot}" if play["distance"] else shot
    return shot + (f" off {_an(play['assist'])} assist" if play["assist"] else "")


def scoring(plays: Sequence[Row]) -> list[Score]:
    scores: list[Score] = []
    us = them = 0
    for play in plays:
        if play["us"] < us or play["them"] < them or (play["us"], play["them"]) == (us, them):
            continue
        ours = play["us"] > us
        points = play["us"] - us if ours else play["them"] - them
        us, them = play["us"], play["them"]
        known = play["points"] == points and play["player"]
        scores.append(
            Score(
                play["quarter"],
                play["clock"] or 0,
                us,
                them,
                ours,
                points,
                play["player"] if known else "",
                _shot(play) if known else "",
            )
        )
    return scores


def credit(scores: Iterable[Score], ours: bool) -> list[tuple[str, int]]:
    """Who scored a team's points over these scores, most first."""
    points: Counter[str] = Counter()
    for score in scores:
        if score.ours is ours and score.scorer:
            points[score.scorer] += score.points
    return points.most_common()


def streaks(scores: Iterable[Score]) -> list[list[Score]]:
    """Stretches in which only one team scored."""
    found: list[list[Score]] = []
    for score in scores:
        if found and found[-1][-1].ours is score.ours:
            found[-1].append(score)
        else:
            found.append([score])
    return found


def size(scores: Iterable[Score]) -> int:
    return sum(score.points for score in scores)


@dataclass
class Course:
    game: Row
    # Earlier and later games of that season and phase against the same team, with this one.
    met: Sequence[Row]
    # The part he asked about: "game", a quarter, overtime or the end.
    part: str
    plays: Sequence[Row]
    scores: list[Score] = field(init=False)

    def __post_init__(self) -> None:
        self.scores = scoring(self.plays)

    @property
    def other(self) -> str:
        return show(self.game["opponent"])


def _asked(plan: Plan, result: Result) -> tuple[str, set[str]]:
    """Which part of which game to tell. A plan over one game's plays gets that game's account too,
    so a play search that misses something can't mislead."""
    if plan.story:
        rows = result.tables[plan.queries[0].id].rows
        return plan.story, {str(row["date"]) for row in rows if row.get("date")}
    text = dump(plan.model_copy(update={"want": "", "claim": ""}))
    days = {table.day for table in result.tables.values() if table.games}
    flowing = '"rows":"plays"' in text or _FLOW.search(text)
    if not flowing or len(days) != 1 or None in days:
        return "", set()
    quarters = set(re.findall(r"quarter==([1-4])", text.replace(" ", "")))
    part = f"q{quarters.pop()}" if len(quarters) == 1 else "game"
    return part, {day for day in days if day}


def course(archive: Archive, plan: Plan, result: Result) -> Course | None:
    """The one game a plan is about, or nothing when it isn't about one game's course."""
    part, dates = _asked(plan, result)
    every = [row for name in sorted(archive.seasons) for row in archive.seasons[name].team_games]
    game = next((row for row in reversed(every) if row["date"] in dates), None)
    if game is None:
        return None
    same = ("season", "phase", "opponent")
    met = [row for row in every if all(row[name] == game[name] for name in same)]
    plays = [
        play
        for play in archive.rows("plays", game["season"], game["phase"], "all")
        if play["date"] == game["date"]
    ]
    return Course(game, met, part, plays)
