"""What the chat knows about this team, and whether a sentence matches it."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.conversation.gate import _unbound_number

MIN_THREES = 50
# What each stat is called, and how it is written in a player's line.
STATS = {
    "three_pct": ("three-point percentage", r"([\d.]+)% from three"),
    "threes": ("three-point attempts", r"on ([\d.]+) threes"),
    "ts": ("true shooting", r"([\d.]+)% true shooting"),
    "points": ("points a game", r"([\d.]+) points"),
    "minutes": ("minutes a game", r"([\d.]+) minutes"),
    "rebounds": ("rebounds a game", r"([\d.]+) rebounds"),
    "assists": ("assists a game", r"([\d.]+) assists"),
    "plus_minus": ("plus-minus", r"plus-minus ([+-][\d.]+)"),
    "games": ("games", r"in (\d+) games"),
}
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
_TREND = re.compile(r"(?P<now>\d+\.\d+)%?[^.;\d]*?\b(?P<way>up|down) from (?P<last>\d+\.\d+)", re.I)
_CLOSE = re.compile(r"\b(?:close|tight|five|5) ?(?:games|points|or fewer|or less)\b", re.I)
_WIDE = re.compile(r"\b(?:ten|10) (?:points )?or more\b|\bblowouts?\b", re.I)
_LABELS = re.compile(r"\b(?:last|their|by) (?:10|5)\b|\b(?:10|5) (?:games|points|or)\b", re.I)
_NICKNAMES = {
    "kat": "Karl-Anthony Towns",
    "deuce": "Miles McBride",
    "mitch": "Mitchell Robinson",
    "jb": "Jalen Brunson",
}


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
_BENCH_ONLY = re.compile(r"\b(?:off the bench|as a reserve|bench minutes)\b", re.I)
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
class Sheet:
    """What the chat knows. Each pair is this season, then last season."""

    team: tuple[str, str]
    league: str
    players: dict[str, tuple[str, str]]
    listed: tuple[str, ...] = ()
    rules: str = ""

    def qualification(self) -> str:
        return "I wouldn't treat my last take as a fact. I can't back it up any further."

    def fallback(self) -> str:
        """A plain true reply for when no draft can be shown."""
        return ""

    @property
    def text(self) -> str:
        lines = [line for line in (*self.team, self.league) if line]
        for name in self.listed:
            now, last = self.players[name]
            lines.append(
                f"{name}: this season {now}" + (f"; last season {last}" if last else "") + "."
            )
        return "\n".join(lines)

    def named(self, text: str) -> tuple[str, ...]:
        names = {k: v for k, v in _NICKNAMES.items() if v in self.players}
        for full in self.players:
            first, _, last = full.lower().partition(" ")
            names |= {first: full, last: full}
        words = re.findall(r"[\w-]+", re.sub(r"['\u2019]s?\b", " ", text.lower()))
        return tuple(dict.fromkeys(names[word] for word in words if word in names))

    def supports(self, sentence: str, subjects: Sequence[str], known: Sequence[str] = ()) -> bool:
        """Every number is one we gave for someone this sentence is about, in the right season."""
        sentence = sentence.replace("\u2212", "-").replace("\u2013", "-")
        named = self.named(sentence)
        if not named or re.match(r"\W*(?:\w+\W+){0,2}(?:he|his|him)\b", sentence, re.I):
            named = (*named, *subjects)
        if _FORMER.search(sentence) or _MAKES.search(sentence) or not self._moved(sentence, named):
            return False
        people = [self.players[name] for name in named]
        sources = [self.team, *people]
        now = " ".join([source[0] for source in sources] + [self.league])
        last = " ".join(source[1] for source in sources)
        given = set(re.findall(r"\d+(?:\.\d+)?", " ".join(known)))
        past = bool(_PAST.search(sentence))
        both = now if not past else last if _LAST_ONLY.search(sentence) else f"{now} {last}"
        for match in _RECORD.finditer(sentence):
            if match[0] not in _RECORD.findall(both) and not set(match[0].split("-")) <= given:
                return False
            if not self._window(sentence, match):
                return False
        rest = _LABELS.sub(" ", _RECORD.sub(" ", sentence))
        allowed = [m for m in _NUMBER.finditer(_RECORD.sub(" ", both))]
        results = {n for record in _RECORD.findall(both) for n in record.split("-")}
        for match in _NUMBER.finditer(rest):
            value, whole = float(match["value"]), "." not in match["value"]
            if match["value"] in given or (whole and not match["percent"] and value in (48, 82)):
                continue
            if whole and not match["percent"] and (value <= 3 or match["value"] in results):
                continue
            if not any(
                float(m["value"]) == value or (whole and abs(float(m["value"]) - value) <= 0.5)
                for m in allowed
                if bool(m["percent"]) == bool(match["percent"]) or not match["percent"]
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

        def one(key: str) -> float:
            match = re.search(STATS[key][1], line)
            return float(match[1]) if match else 0.0

        if not re.search(STATS[stat][1], line):
            return None
        if stat == "three_pct" and one("threes") * one("games") < MIN_THREES:
            return None
        return one(stat)

    def _moved(self, sentence: str, named: Sequence[str]) -> bool:
        """Words like down or squeezed have to match the change, when it's clear who they mean."""
        if len(set(named)) != 1:
            return True
        name = named[0]
        if _BENCH_ONLY.search(sentence) and re.search(r"\d", sentence):
            if ", with " in self.players[name][0]:
                return False
        for match in _MOVED.finditer(sentence):
            stat = match["stat"].lower()
            change = self.value(name, _MOVED_STAT.get(stat, stat), "change")
            if change and (change > 0) != bool(match["up"]):
                return False
        return True

    def _window(self, sentence: str, match: re.Match[str]) -> bool:
        """A record followed by its kind of game has to be the record for that kind."""
        after = re.split(r"\d+-\d+|[,;]| and ", sentence[match.end() :])[0]
        for said, label in ((_CLOSE, "five or fewer"), (_WIDE, "ten or more")):
            if said.search(after):
                return any(f"{match[0]} in games decided by {label}" in line for line in self.team)
        return True
