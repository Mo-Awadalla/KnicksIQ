"""What the chat knows about this team, and whether a sentence matches it."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from app.conversation.gate import _unbound_number, roster_question
from app.conversation.season_facts import PlayerSeason, Record, SeasonFacts
from app.services.player_identity import mentions, named_players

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
_CLOSE = re.compile(r"\b(?:(?:close|tight) games|(?:five|5) (?:points|or fewer|or less))\b", re.I)
_WIDE = re.compile(r"\b(?:ten|10) (?:points )?or more\b|\bblowouts?\b", re.I)
_LABELS = re.compile(r"\b(?:last|their|by) (?:10|5)\b|\b(?:10|5) (?:games|points|or)\b", re.I)
_WINDOWS = {
    "clutch_record": re.compile(r"\b(?:clutch|crunch time)\b", re.I),
    "close_record": _CLOSE,
    "blowout_record": _WIDE,
    "home_record": re.compile(r"\bat home\b", re.I),
    "road_record": re.compile(r"\b(?:on the road|away from home)\b", re.I),
    "last10_record": re.compile(r"\blast (?:10|ten)\b", re.I),
    "winning_teams_record": re.compile(r"\bagainst teams with winning records\b", re.I),
}
_UNIT = re.compile(
    r"\s+(?:(?P<three_pct>from (?:three|deep|3))|(?P<ts>true shooting|TS)|"
    r"(?P<points36>points? per 36)|(?P<fga>field goal attempts?|fga)|(?P<touches>touches)|"
    r"(?P<minutes>minutes?)|(?P<points>points?|ppg)|(?P<rebounds>rebounds?|boards?)|"
    r"(?P<assists>assists?)|(?P<games>games?)|(?P<starts>starts?)|(?P<threes>threes))\b",
    re.I,
)
_PLUS_MINUS = re.compile(r"\bplus[- ]minus(?: (?:is|of|at))? $", re.I)
_RECORD_BOUNDARY = re.compile(r"\d+-\d+|[,;]| and ", re.I)


def _compared_rates(text: str) -> dict[int, tuple[str, int]]:
    """An omitted unit repeats the corresponding current rate."""
    per36 = "per 36" in text
    if not (per36 or text.count("%") >= 2) or not (split := _PAST.search(text)):
        return {}
    now, last = [], []
    for number in _NUMBER.finditer(text):
        if number["percent"] or per36 and "." in number[0]:
            (now if number.start() < split.start() else last).append(number)
    if len(now) != len(last):
        return {}
    pairs = {}
    for current, previous in zip(now, last, strict=True):
        unit = _UNIT.match(text, current.end())
        if unit and (unit.lastgroup in _RATES or unit.lastgroup == "points36"):
            pairs[current.start()] = (unit.lastgroup, 0)
            pairs[previous.start()] = (unit.lastgroup, 1)
    return pairs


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

# Percentages, starts and minutes describe outcomes, not assignments, coverage or fault.
_INFERENCE = re.compile(
    r"\b(?:"
    # Role and defensive attention.
    r"(?:roles?|usage|responsibilities|assignment) (?:[\w']+ ){0,3}"
    r"(?:chang\w*|different|same|unchanged|steady|stable|shr\w*|grew|expanded|reduced|cut)|"
    r"(?:same|different|new|smaller|bigger|reduced|expanded|unchanged) (?:\w+ )?roles?|"
    r"not (?:his|their|the|a change in (?:his|their)) roles?|"
    r"(?:defenses?|defenders?|opponents?|teams?|guys|they) (?:[\w']+ ){0,3}"
    r"(?:sag\w*|back\w* off|help\w* off|play\w* off|ignor\w*|cheat\w* off|"
    r"double(?:d|s|[- ]team\w*)?|doubling|trap\w*|blitz\w*|pack\w* the paint|"
    r"(?:leave|leaving|left|give|giving|gave) (?:\w+ ){1,3}(?:open|space|room))|"
    r"(?:gets?|got|getting|being|been|is|was|are|were|he's|they're) (?:[\w']+ ){0,2}"
    r"(?:left open|wide open|doubled|trapped|beaten (?:on defense|off the dribble))|"
    # Shot difficulty, as distinct from conversion.
    r"(?:more|fewer|less|same|extra) (?:touches|(?:late[- ]clock|contested) shots)|"
    r"(?:touches|mid[- ]?range (?:shooting|efficiency)|rim (?:shooting|finishing)) "
    r"(?:[\w']+ ){0,3}(?:up|down|better|worse|dried|dropped|increased|decreased|fallen)|"
    r"(?:takes?|took|taking|gets?|got|getting|finds?|finding|has|had|having|miss\w*|bricking) "
    r"(?:[\w']+ ){0,3}(?:clean\w*|open|eas\w*|tough\w*|hard\w*|contested|uncontested|"
    r"better|worse|same) (?!number of )(?:\w+ ){0,2}(?:looks?|shots?|jumpers?|threes)|"
    r"(?:shot quality|quality of (?:his|their|the) shots|"
    r"(?:looks?|shots) (?:is|are|were|was|have|haven't|had|stayed)) (?:[\w']+ ){0,3}"
    r"(?:there|same|unchanged|open|clean\w*|contested|different|easier|harder|tougher|"
    r"improved|worse|better|changed|deteriorated)|"
    # Blame or a physical explanation.
    r"(?:is|are|was|were|it's|that's|he's|they're) (?:\w+ ){0,2}"
    r"(?:(?:[\w']+ )?fault|to blame|on (?:him|them|the (?:wings|shooters|players)))|"
    r"(?:is|are|was|were|he's|they're|isn't|aren't) (?:\w+ ){0,2}"
    r"(?:gassed|exhausted|fatigued|tired|running out of gas)|"
    r"(?:his|their) legs (?:are|were|look) (?:gone|dead|shot|tired|heavy)|"
    r"(?:fatigue|tired legs) (?:is|was|caused|explains?)|"
    r"(?:it's|that's|because of|due to|comes down to) (?:[\w']+ ){0,2}fatigue"
    r")\b",
    re.I,
)
_QUALIFIED = re.compile(
    r"\b(?:if|maybe|might|could|may|would|probably|possibly|perhaps|seems?|suspect|"
    r"i'd|i wouldn't|can (?:get|be|give|leave)|i (?:don't )?(?:think|guess|believe|bet)|"
    r"my (?:guess|read|take|hunch)|(?:goal|point|plan|idea|aim) is to|"
    r"(?:can't|cannot|couldn't|don't|doesn't|won't|wouldn't|not|never) "
    r"(?:\w+ ){0,2}(?:know|tell|see|say|show|prove|mean|blame|pin|confirm|rule out|"
    r"proof|evidence|sure|clear|necessarily|convinced|saying)|"
    r"(?:sure|certain|confident)\b[^;]*,\s*not that|"
    r"no (?:way|proof|evidence)|unclear|hard to (?:tell|say)|too (?:few|early) to)\b",
    re.I,
)
_CONTRAST = re.compile(r";|\b(?:but|yet|however|whereas)\b|,\s*(?:so|and)\b", re.I)


def unqualified(text: str, claim: re.Pattern[str]) -> bool:
    """A caveat about one thing doesn't qualify a new assertion after 'but'."""
    text = text.replace("\u2019", "'")
    for match in claim.finditer(text):
        before = text[: match.start()]
        # A proposal covers its intended effect, not the facts offered as its basis.
        if before.lower().lstrip().startswith(("i'd ", "i would ")):
            before = re.split(r"\b(?:since|because)\b", before, flags=re.I)[-1]
            before = before.replace(", so ", " so ")
        context = _CONTRAST.split(before)[-1] + match[0]
        if not _QUALIFIED.search(context) and not re.match(
            r",?\s*(?:i|we) (?:can't tell|can't see|don't know)\b", text[match.end() :], re.I
        ):
            return True
    return False


def unsupported_inference(text: str) -> bool:
    return unqualified(text, _INFERENCE)


_ACQUIRE = re.compile(
    r"\b(?:go after|trade for|bring in|acquire|target|deal for|my pick is)\s+(?:a |an )?$", re.I
)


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

    def record(self, key: str) -> Record | None:
        if key == "record" and "clutch_record" in self.records:
            key = "clutch_record"
        return self.records.get(key)

    def matches(self, match: re.Match[str], metric: str | None) -> bool:
        value = float((match["sign"] or "") + match["value"])
        rounding = 0.5 if "." not in match["value"] else 0
        if self.player and metric == "starts":
            return value == self.player.starts
        if self.player and metric == "bench_games":
            return value == self.player.games - self.player.starts
        return any(
            (key == metric or not metric and key not in {"points36", "fga"})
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
        """Keep a named player's sample when review removes the take about him."""
        if len(subjects) != 1 or not (player := self.players[subjects[0]][0].player):
            return ""
        line = f"{player.full_name} averages {player.metrics['points']:.1f} points per game"
        if "three_pct" in player.metrics:
            line += f" and shoots {player.metrics['three_pct']:.1f}% from three"
        line += f" in {player.games} regular-season games ({self.seasons[0].season})."
        if 0 < player.starts < player.games:
            line += (
                f" That includes {player.starts} {'start' if player.starts == 1 else 'starts'} "
                f"and {player.games - player.starts} off the bench."
            )
        if last := self.players[subjects[0]][1].player:
            line += f" Last season he averaged {last.metrics['points']:.1f} points per game"
            if "three_pct" in last.metrics and "three_pct" in player.metrics:
                line += f" and shot {last.metrics['three_pct']:.1f}% from three"
            line += f" in {last.games} games. That alone can't tell us if his role changed."
        return line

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
        record = self.team[past].record(windows[0] if windows else "record")
        return record.won - record.lost if record and record.games else None

    def supports(self, sentence: str, subjects: Sequence[str], known: Sequence[str] = ()) -> bool:
        """Every number is one we gave for someone this sentence is about, in the right season."""
        sentence = (
            sentence.replace("\u2212", "-").replace("\u2013", "-").replace("per-36", "per 36")
        )
        if unsupported_inference(sentence):
            return False
        if (
            known
            and roster_question(known[-1])
            and any(
                player.choices and _ACQUIRE.search(sentence[: player.start])
                for player in mentions(self.players, sentence)
            )
        ):
            return False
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
            after = _RECORD_BOUNDARY.split(sentence[match.end() :], maxsplit=1)[0]
            before = _RECORD_BOUNDARY.split(sentence[: match.start()])[-1]
            kind = next(
                (key for side in (after, before) for key, p in _WINDOWS.items() if p.search(side)),
                None,
            )
            if not any(
                str(record) == match[0] and (not kind or key == kind)
                for window in records
                for key, record in window.items()
            ):
                return False
        rest = _LABELS.sub(" ", _RECORD.sub(" ", sentence))
        paired = _compared_rates(rest) if past and len(set(named)) == 1 else {}
        for match in _NUMBER.finditer(rest):
            unit = _UNIT.match(rest, match.end())
            metric = unit.lastgroup if unit else None
            sample = periods
            if pair := paired.get(match.start()):
                metric = metric or pair[0]
                sample = (pair[1],)
            before = rest[: match.start()]
            if match[0] == "36" and before.lower().endswith("per "):
                continue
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
            sources = [self.players[name][i] for name in people for i in sample]
            if not people or not metric:
                sources.extend(self.team[i] for i in sample)
                if 0 in sample:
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
