"""What the chat knows about this team, and whether a sentence matches it."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from app.conversation.gate import _unbound_number
from app.conversation.season_facts import PlayerSeason, Record, SeasonFacts
from app.services.player_identity import named_players

MIN_THREES = 50
STATS = {
    "three_pct": "three-point percentage",
    "threes": "three-point attempts",
    "ts": "true shooting",
    "points": "points a game",
    "minutes": "minutes a game",
    "rebounds": "rebounds a game",
    "assists": "assists a game",
    "plus_minus": "plus-minus",
    "games": "games",
}
_RATES = {"three_pct", "ts", "fg_pct", "opponent_fg_pct"}
_NUMBER = re.compile(
    r"(?<![\w.])(?P<sign>[+-])?(?P<value>\d+(?:\.\d+)?)(?![\w]|\.\d)(?P<percent>%)?"
)
_RECORD = re.compile(r"(?<![\w.])\d+-\d+(?![\w]|-\d)")
_PAST = re.compile(
    r"\blast (?:season|year)|\ba year ago\b|\b(?:from|after|versus|vs\.?|against) "
    r"(?:about |around |a |his )?(?=[+-]?\d)",
    re.I,
)
_LAST_ONLY = re.compile(r"\b(?:shot|had|averaged|was at|were at)\b.*\blast (?:season|year)\b", re.I)
_COMPLETE = re.compile(
    r"\b(?:is|was|has been|have had|played|it's|that's) (?:a |the )?(?:full|complete|entire) "
    r"(?:regular )?season\b",
    re.I,
)
_TREND = re.compile(r"(?P<now>\d+\.\d+)%?[^.;\d]*?\b(?P<way>up|down) from (?P<last>\d+\.\d+)", re.I)
_CLOSE = re.compile(r"\b(?:close|tight|five|5) ?(?:games|points|or fewer|or less)\b", re.I)
_WIDE = re.compile(r"\b(?:ten|10) (?:points )?or more\b|\bblowouts?\b", re.I)
_LABELS = re.compile(r"\b(?:last|their|by) (?:10|5)\b|\b(?:10|5) (?:games|points|or)\b", re.I)
_WINDOWS = {
    "close_record": _CLOSE,
    "blowout_record": _WIDE,
    "home_record": re.compile(r"\bat home\b", re.I),
    "road_record": re.compile(r"\b(?:on the road|away from home)\b", re.I),
    "last10_record": re.compile(r"\blast (?:10|ten)\b", re.I),
    "winning_teams_record": re.compile(r"\bagainst teams with winning records\b", re.I),
}
_UNIT = re.compile(
    r"\s+(?:(?P<three_pct>from (?:three|deep|3))|(?P<ts>true shooting|TS)|"
    r"(?P<minutes>minutes?)|(?P<points>points?|ppg)|(?P<rebounds>rebounds?|boards?)|"
    r"(?P<assists>assists?)|(?P<games>games?)|(?P<starts>starts?)|(?P<threes>threes))\b",
    re.I,
)
_PLUS_MINUS = re.compile(r"\bplus[- ]minus(?: (?:is|of|at))? $", re.I)


_THREE_TALK = re.compile(
    r"\b(?:from|on|for) three\b|\b(?:his |their |the |shoot |shooting |more |fewer )?threes\b|"
    r"\bthree[- ]point (?:shooting|percentage|shot|shots|rate|number|shooter)\b",
    re.I,
)
_HEADCOUNT = re.compile(
    r"\b(?:decided by|within) (?:five|ten)(?: points)?(?: or (?:fewer|less|more))?\b|\b\d0s\b|"
    r"\b(?:one|two|three) (?:of|guys?|players?|starters?|wings?|guards?|bigs?|shooters?|things?|"
    r"numbers?|reasons?|spots?|sides?|ways?)\b|"
    r"\b(?:the|those|these|that|this|no|any|other|last|first|next|number|which|every|\w+er) "
    r"(?:one|two|three)\b"
    r"(?! (?:points?|rebounds?|boards?|assists?|steals?|blocks?|threes?|wins?|losses|games?))",
    re.I,
)
_ROLE = re.compile(r"\b(?:off the bench|as a (?:reserve|starter)|bench minutes)\b", re.I)
_ROLE_COUNT = re.compile(r"\b(?:\d+ starts?|off the bench \d+ times?)\b", re.I)
_FORMER = re.compile(r"\b(?:thibs|thibodeau)\b", re.I)  # models still think he coaches here
_MAKES = re.compile(r"\bmak(?:es|ing) (?:\w+ )?(?:fewer|more|less)\b", re.I)
_MOVED = re.compile(
    r"\b(?P<stat>minutes|scoring|rebounds|rebounding|boards|assists|passing|"
    r"true shooting|plus-minus)"
    r"(?: (?:is|are|has|have|been|getting|keep|also|still|all|really|just|way|well|even))* "
    r"(?:(?P<down>down|slid|slipped|slipping|dropped|dropping|fallen|fell|shrunk|shrinking|squeezed|cut)"
    r"|(?P<up>up|jumped|climbed|climbing|risen|rising|grown))\b(?! to\b)",
    re.I,
)
_MOVED_STAT = {
    "scoring": "points",
    "rebounding": "rebounds",
    "boards": "rebounds",
    "passing": "assists",
    "true shooting": "ts",
    "plus-minus": "plus_minus",
}


@dataclass(frozen=True)
class Line:
    """The writer sees text. Verification uses the original measurements, never the text."""

    text: str = ""
    values: Mapping[str, float] = field(default_factory=dict)
    records: Mapping[str, Record] = field(default_factory=dict)
    player: PlayerSeason | None = None

    def matches(self, match: re.Match[str], metric: str | None) -> bool:
        value = float((match["sign"] or "") + match["value"])
        rounding = 0.5 if "." not in match["value"] else 0
        if self.player and metric == "starts":
            return value == self.player.starts
        if self.player and metric == "bench_games":
            return value == self.player.games - self.player.starts
        return any(
            (not metric or key == metric)
            and (not match["percent"] or key in _RATES)
            and abs(actual - value) <= rounding
            for key, actual in self.values.items()
        )


@dataclass(frozen=True)
class Sheet:
    """Each pair is this season, then last season."""

    team: tuple[Line, Line]
    league: Line
    players: dict[str, tuple[Line, Line]]
    listed: tuple[str, ...] = ()
    rules: str = ""
    seasons: tuple[SeasonFacts, ...] = ()

    def qualification(self) -> str:
        return "I wouldn't treat my last take as a fact. I can't back it up any further."

    def fallback(self, subjects: Sequence[str]) -> str:
        """A plain true reply for when no draft can be shown."""
        return ""

    @property
    def text(self) -> str:
        lines = [line.text for line in (*self.team, self.league) if line.text]
        for name in self.listed:
            now, last = self.players[name]
            lines.append(
                f"{name}: this season {now.text}"
                + (f"; last season {last.text}" if last.text else "")
                + "."
            )
        return "\n".join(lines)

    def named(self, text: str) -> tuple[str, ...]:
        return named_players(self.players, text)

    def role_basis(self, message: str, subjects: Sequence[str]) -> str | None:
        """Explain an existing average without passing it off as a role-specific split."""
        if len(subjects) != 1 or not re.fullmatch(
            r"(?:is|are|was|were) (?:that|this|those|these)(?: numbers| stats)? "
            r"(?:just |only )?(?:as a (?:starter|reserve)|off the bench)[?.!]*",
            message.strip(),
            re.I,
        ):
            return None
        player = self.players[subjects[0]][0].player
        if not player or not 0 < player.starts < player.games:
            return None
        return (
            f"The {self.seasons[0].season} averages for {player.full_name} cover all "
            f"{player.games} appearances: "
            f"{player.starts} {'start' if player.starts == 1 else 'starts'} and "
            f"{player.games - player.starts} off the bench. It's not a role-specific average."
        )

    def record_margin(self, sentence: str) -> int | None:
        windows = [key for key, pattern in _WINDOWS.items() if pattern.search(sentence)]
        past = bool(re.search(r"\b(?:last (?:season|year)|a year ago)\b", sentence, re.I))
        if len(windows) > 1 or (past and re.search(r"\bthis (?:season|year)\b", sentence, re.I)):
            return None
        records = self.team[past].records
        record = records.get(windows[0] if windows else "record")
        return record.won - record.lost if record and record.games else None

    def supports(self, sentence: str, subjects: Sequence[str], known: Sequence[str] = ()) -> bool:
        """Every number is one we gave for someone this sentence is about, in the right season."""
        sentence = sentence.replace("\u2212", "-").replace("\u2013", "-")
        named = self.named(sentence)
        if not named or re.match(r"\W*(?:\w+\W+){0,2}(?:he|his|him)\b", sentence, re.I):
            named = (*named, *subjects)
        if _FORMER.search(sentence) or _MAKES.search(sentence) or not self._moved(sentence, named):
            return False
        past = bool(_PAST.search(sentence))
        if _COMPLETE.search(sentence):
            if len(self.seasons) <= int(past) or not self.seasons[past].complete:
                return False
        periods = (0,) if not past else (1,) if _LAST_ONLY.search(sentence) else (0, 1)
        records = [self.team[i].records for i in periods]
        for match in _RECORD.finditer(sentence):
            after = re.split(r"\d+-\d+|[,;]| and ", sentence[match.end() :])[0]
            kind = next((key for key, pattern in _WINDOWS.items() if pattern.search(after)), None)
            if not any(
                str(record) == match[0] and (not kind or key == kind)
                for window in records
                for key, record in window.items()
            ):
                return False
        rest = _LABELS.sub(" ", _RECORD.sub(" ", sentence))
        for match in _NUMBER.finditer(rest):
            unit = _UNIT.match(rest, match.end())
            metric = unit.lastgroup if unit else None
            before = rest[: match.start()]
            if _PLUS_MINUS.search(before):
                metric = "plus_minus"
            elif before.lower().endswith("started "):
                metric = "starts"
            elif before.lower().endswith("off the bench "):
                metric = "bench_games"
            elif metric == "points" and re.search(
                r"\b(?:allow(?:ed|ing)?|gave up|giving up) $", before, re.I
            ):
                metric = "allowed"
            elif metric == "games" and re.match(
                r" games? (?:have|has|with) no usable", rest[match.end() :], re.I
            ):
                metric = "missing"
            if not metric and not match["percent"] and match["value"].isdigit():
                value = int(match["value"])
                if (
                    value <= 3
                    or value == 48
                    or any(value in record for window in records for record in window.values())
                ):
                    continue
            people = () if metric in {"allowed", "missing"} else named
            if len(people) > 1:
                people = self.named(rest[: match.start()])[-1:] or named[:1]
            sources = [self.players[name][i] for name in people for i in periods]
            if not people or not metric:
                sources.extend(self.team[i] for i in periods)
                if 0 in periods:
                    sources.append(self.league)
            if any(source.matches(match, metric) for source in sources):
                continue
            if metric or not any(
                match[0] == other[0] for line in known for other in _NUMBER.finditer(line)
            ):
                return False
        words = _HEADCOUNT.sub(" ", _THREE_TALK.sub(" ", _NUMBER.sub(" ", rest)))
        if _unbound_number(words):
            return False
        if (trend := _TREND.search(sentence)) and len(re.findall(r"\d\.\d", sentence)) == 2:
            rose = float(trend["now"]) > float(trend["last"])
            return rose == (trend["way"].lower() == "up")
        return True

    def value(self, name: str, stat: str, season: str) -> float | None:
        if season == "change":
            now, last = self.value(name, stat, "now"), self.value(name, stat, "last")
            return None if now is None or last is None else round(now - last, 1)
        line = self.players[name][season == "last"]

        if stat == "three_pct" and line.player and line.player.three_attempts < MIN_THREES:
            return None
        return line.values.get(stat)

    def _moved(self, sentence: str, named: Sequence[str]) -> bool:
        """Words like down or squeezed have to match the change, when it's clear who they mean."""
        if len(set(named)) != 1:
            return True
        name = named[0]
        if _ROLE.search(sentence) and re.search(r"\d", _ROLE_COUNT.sub(" ", sentence)):
            player = self.players[name][0].player
            if player and 0 < player.starts < player.games:
                return False
        for match in _MOVED.finditer(sentence):
            stat = match["stat"].lower()
            change = self.value(name, _MOVED_STAT.get(stat, stat), "change")
            if change and (change > 0) != bool(match["up"]):
                return False
        return True
