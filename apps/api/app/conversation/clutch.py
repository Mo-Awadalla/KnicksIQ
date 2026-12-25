"""Read a game's plays and count the clutch ones.

Clutch is the last five minutes of the fourth quarter, or overtime, with the score within five
before the play. A game can go in and out of it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import Enum
from typing import NamedTuple

WINDOW_SECONDS = 300
WITHIN = 5


class State(Enum):
    NORMAL = "normal"
    CLUTCH = "clutch"
    COUNTED = "counted"
    REJECTED = "rejected"


class Play(NamedTuple):
    period: int
    clock: str
    team: str | None
    player: str | None
    kind: str
    shot: str | None
    text: str
    home: int
    away: int


@dataclass
class Tally:
    made: int = 0
    shots: int = 0
    free_made: int = 0
    free: int = 0
    points: int = 0

    def add(self, play: Play) -> None:
        if play.kind == "free_throw":
            # The description is right where the made or missed label is not.
            made = "miss" not in play.text.lower()
            self.free += 1
            self.free_made += made
            self.points += made
        elif play.kind in ("made_shot", "missed_shot"):
            made = play.kind == "made_shot"
            self.shots += 1
            self.made += made
            self.points += made * (3 if play.shot == "3pt" else 2)

    def merge(self, other: Tally) -> None:
        self.made += other.made
        self.shots += other.shots
        self.free_made += other.free_made
        self.free += other.free
        self.points += other.points

    @property
    def rate(self) -> float | None:
        return round(100 * self.made / self.shots, 1) if self.shots else None


def seconds_left(clock: str) -> float:
    minutes, _, seconds = clock.rpartition(":")
    return int(minutes or 0) * 60 + float(seconds)


def next_state(play: Play, home: int, away: int) -> State:
    late = play.period >= 4 and seconds_left(play.clock) <= WINDOW_SECONDS
    return State.CLUTCH if late and abs(home - away) <= WITHIN else State.NORMAL


@dataclass
class GameReader:
    """One game. `home` and `away` are the score so far, since some plays carry no score."""

    home: int = 0
    away: int = 0
    state: State = State.NORMAL
    was_clutch: bool = False
    knicks: Tally = field(default_factory=Tally)
    opponents: Tally = field(default_factory=Tally)
    players: dict[str, Tally] = field(default_factory=dict)

    def read(self, play: Play) -> None:
        self.state = next_state(play, self.home, self.away)
        if self.state is State.CLUTCH:
            self.was_clutch = True
            if play.team == "NYK":
                self.knicks.add(play)
                if play.player:
                    self.players.setdefault(play.player, Tally()).add(play)
            elif play.team:
                self.opponents.add(play)
        self.home, self.away = max(self.home, play.home), max(self.away, play.away)

    def finish(self, final: tuple[int, int]) -> State:
        """Plays that don't add up to the final score can't be trusted."""
        self.state = State.COUNTED if (self.home, self.away) == final else State.REJECTED
        return self.state


@dataclass
class SeasonClutch:
    won: int = 0
    lost: int = 0
    rejected: int = 0
    knicks: Tally = field(default_factory=Tally)
    opponents: Tally = field(default_factory=Tally)
    players: dict[str, Tally] = field(default_factory=dict)

    @property
    def games(self) -> int:
        return self.won + self.lost

    def add(self, plays: Iterable[Play], final: tuple[int, int], knicks_home: bool) -> None:
        reader = GameReader()
        for play in plays:
            reader.read(play)
        if reader.finish(final) is State.REJECTED:
            self.rejected += 1
            return
        if not reader.was_clutch:
            return
        won = (final[0] > final[1]) == knicks_home
        self.won += won
        self.lost += not won
        self.knicks.merge(reader.knicks)
        self.opponents.merge(reader.opponents)
        for name, tally in reader.players.items():
            self.players.setdefault(name, Tally()).merge(tally)
