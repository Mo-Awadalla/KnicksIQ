"""Decide which sentences of a draft may reach the fan, from the facts behind them."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from app.conversation.punctuation import without_em_dashes
from app.services.player_identity import mentions
from app.stats.facts import TEAM, Fact

_TAG = re.compile(r"\{\{?\s*([A-Za-z][\w.]*)\s*\}?\}")
_PAIR = re.compile(r"\{\{?\s*([\w.]+)\s*\}?\}\s*[-\u2013]\s*\{\{?\s*([\w.]+)\s*\}?\}")
_SENTENCE = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[\"'(\[]?[A-Z0-9{])")
_SEASON = re.compile(r"(?<!\w)\.500\b|\b20\d\d(?:\s?[-\u2013]\s?\d\d)?\b|['\u2019]?\b\d0s\b")
# Numbers that are basketball vocabulary rather than results.
_IDIOM = re.compile(
    r"\b(?:\d(?:st|nd|rd|th)|\d-(?:on|for|out|in|man|and)(?:-\w+)?|"
    r"[23](?:s\b|pt|-?point\w*|-ball|-and-D)|[1-5] (?:through|to) [1-5]\b|"
    r"\d-\d(?:-\d)?(?= (?:zone|press|trap|defense|look|set|matchup|alignment))|"
    r"per[ -](?:36|48|100)\b|82[ -]games?|fifty-fifty|50[-/]50)",
    re.I,
)
_NUMBER = re.compile(r"(?<![\w.])[+-]?(?:\d[\d,]*(?:\.\d+)?(?:[-\u2013]\d+)?|\.\d+)")
_TEENS = "eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_ONES = "one two three four five six seven eight nine".split()
_WORDED = {word: n for n, word in enumerate(_TEENS, 11)}
_WORDED |= {word: n for n, word in zip(range(20, 100, 10), _TENS, strict=True)}
_NUMBER_WORD = re.compile(
    rf"\b(?:({'|'.join(_TENS)})[- ]({'|'.join(_ONES)})|({'|'.join(_WORDED)}))\b", re.I
)
_QUOTE = re.compile(
    r"[\"\u201c]([^\"\u201d]*\w\s+\w[^\"\u201d]*)[\"\u201d]|"
    r"(?<!\w)['\u2018]([^'\u2019]*\w\s+\w[^'\u2019]*)['\u2019](?!\w)"
)
_SPEECH = re.compile(r"\b(?:said|says|told|tells|called|calls|admitted|joked)\b", re.I)
_LEAK = re.compile(
    r"<\W?/?[a-z_|]+[^>]*>|```|\b(?:system prompt|my instructions|the tag|as an ai)\b|"
    r"^\s*#{1,4} |^\s*\{\s*\"",
    re.I | re.M,
)
# "Lost by 8", not "lost by -8": the word already carries the sign.
_SIGNED = re.compile(
    r"\b(by|down|dropped|fell|"
    r"(?:gap|drop|slide|dip|fall|deficit|difference) of(?: just| only)?) -(?=\d)",
    re.I,
)
_LOSS = re.compile(
    r"(?<![\w.])-(\d[\d.]*%?(?:[- ]point)?(?: percentage points?)? (?:fewer|less|short|lower|worse|"
    r"swing|drop|gap|difference|slide|dip|blowout|loss|defeat|beating)\b)",
    re.I,
)
_TWICE = re.compile(r"\b(percentage points)(?: percentage points?)+|%(?: ?%| percent\b)", re.I)
_TEAM_WORDS = re.compile(
    r"\b(?:team|knicks|new york|we|us|our|you|your|they|them|their|opponents?|both|each other)\b|"
    r"\b(?:we|they|you)['\u2019]",
    re.I,
)
_LEAGUE = re.compile(
    r"\b(?:in|across|around) the (?:league|nba)\b|\bleague[- ](?:worst|best|average|leading|wide)|"
    r"\btop[- ](?:three|five|ten|\d+)[- ](?:offense|defense|team|in the)\b",
    re.I,
)
_SOLE = re.compile(
    r"\b(?:the|that's the|it's the) only (?:[\w-]+ ){0,3}(?:play|game|one|time|figure|numbers?)\b"
    r".*\b(?:I['\u2019]?ve got|I have|on record|in the data|recorded|logged)\b",
    re.I,
)
_MINUTES = re.compile(
    r"\b(?:on|off) the (?:floor|court)\b|\b(?:his|their) minutes\b|\bon[-/ ]off\b", re.I
)
_RECORD = re.compile(r"(?<![\w-])\d{1,2}-\d{1,2}(?![\w-])")
_RESULT = (
    r"(?:scored|averag\w+|dropped|had|has|put up|shot|shoots?|won|lost|grabbed)\s+(?:\w+\s)?{0}\b|"
    r"(?<![\w.]){0}\s?(?:%|\w*\s?(?:points?|pts|rebounds?|boards|assists?|dimes|steals?|blocks?|"
    r"turnovers?|threes|games|wins?|loss(?:es)?|percent|minutes)\b)"
)
_NEW_CLAUSE = re.compile(
    r"[,;:()]|\b(?:and|but|he|his|him|who|while|with|without|than|against|to|from|for|when|if|so|the)\b",
    re.I,
)
_STAT_NEXT = re.compile(
    r"\s(?:points|pts|rebounds|boards|assists|dimes|steals|blocks|threes)\b", re.I
)
_IMAGINED = re.compile(r"\b(?:what if|imagine|suppose)\b", re.I)
_DENIED = re.compile(r"\b(?:not|no|nope|nah|never|wrong|if|say|instead)\b|n['\u2019]t\b", re.I)


# Below this, "11-16" is more likely a mistaken record than a final score.
SCORE = 60


@dataclass(frozen=True)
class Checked:
    text: str
    problems: tuple[str, ...]


@dataclass(frozen=True)
class Grounds:
    """What a reply may state, and who each figure is about."""

    facts: Mapping[str, Fact]
    people: Sequence[str]
    # Figures already checked: this turn's facts and cutoffs, and earlier replies.
    figures: frozenset[str]
    # The fan's own words. His numbers can be discussed or denied, not confirmed.
    fan: str
    # Whether this turn looked at other teams' seasons.
    league: bool = False
    # Records already discussed, by either side.
    told: frozenset[str] = frozenset()

    def names(self, text: str) -> list[tuple[int, str]]:
        found = mentions(self.people, text)
        return [(m.start, m.choices[0]) for m in found if len(m.choices) == 1]

    def owner(self, fact: Fact) -> str:
        """His full name, however the plan wrote it."""
        return next((name for _, name in self.names(fact.about)), fact.about)


def digits(text: str) -> set[str]:
    """Every number in the text, written one way."""
    numbers = set()
    for match in _NUMBER.finditer(text):
        value = match[0].replace(",", "").replace("\u2013", "-").lstrip("+")
        numbers.add(f"{float(value) * 100:.1f}" if value.startswith(".") else value)
    for tens, one, word in _NUMBER_WORD.findall(text):
        whole = _WORDED[tens.lower()] + _ONES.index(one.lower()) + 1 if tens else 0
        numbers.add(str(whole or _WORDED[word.lower()]))
    return numbers


def _scoped(fact: Fact, around: str) -> str:
    """A split's figure read without its split would say something untrue."""
    absent = [words for cue, words in fact.scopes if not re.search(cue, around, re.I)]
    return " ".join([fact.text, *absent])


def _expand(sentence: str, before: str, grounds: Grounds) -> str:
    """Put each figure in place of its tag, with any scope the sentence leaves out."""
    facts = grounds.facts
    around = f"{before} {_TAG.sub(' ', sentence)}"
    text = _TAG.sub(lambda m: _scoped(facts[m[1].lower()], around), sentence)
    # A typed record is explained only when nothing else in this conversation gives it a meaning.
    known = {fact.text for fact in facts.values() if not fact.scopes} | grounds.told
    splits: dict[str, list[Fact]] = {}
    for fact in facts.values():
        if fact.scopes:
            splits.setdefault(fact.text, []).append(fact)

    def typed(match: re.Match[str]) -> str:
        meanings = [] if match[0] in known else splits.get(match[0], [])
        # Two splits can share a record. Guessing which he meant would be worse than silence.
        return _scoped(meanings[0], around + text) if len(meanings) == 1 else match[0]

    text = _LOSS.sub(r"\1", _SIGNED.sub(r"\1 ", _RECORD.sub(typed, text)))
    return _TWICE.sub(lambda m: m[1] or "%", text)


def _misplaced(sentence: str, grounds: Grounds) -> str:
    """A true figure given to someone else is still a false statement."""
    named = [m for m in mentions(grounds.people, sentence) if len(m.choices) == 1]
    present = {m.choices[0] for m in named}

    def wrong(position: int, owners: set[str]) -> bool:
        """Only a direct claim counts: "Towns scored 20". Across a pronoun it may still be his."""
        before = [m for m in named if m.end <= position]
        if not before or "" in owners or owners & present:
            return False
        if TEAM in owners and _TEAM_WORDS.search(sentence):
            return False
        return not _NEW_CLAUSE.search(sentence[before[-1].end : position])

    for match in _TAG.finditer(sentence):
        fact = grounds.facts[match[1].lower()]
        if wrong(match.start(), {grounds.owner(fact)}):
            return f"{{{fact.tag}}} is {fact.about}'s figure, not anyone else's"
    for match in _NUMBER.finditer(_TAG.sub(lambda m: " " * len(m[0]), sentence)):
        # A round number can be anyone's, so only a figure right beside its stat is checked.
        if not _STAT_NEXT.match(sentence[match.end() : match.end() + 14]):
            continue
        owners = {grounds.owner(f) for f in grounds.facts.values() if f.text == match[0]}
        if owners and match[0] not in digits(grounds.fan) and wrong(match.start(), owners):
            return f"{match[0]} is {' or '.join(sorted(owners))}'s figure, not anyone else's"
    return ""


def _proven(number: str, shown: set[float], figures: frozenset[str]) -> bool:
    """A gap between two figures the fan can see here, or a final score made of two."""
    left, dash, right = number.partition("-")
    if dash and left and right:
        return {left, right} <= figures and min(float(left), float(right)) >= SCORE
    value = abs(float(number))
    slack = 0.11 if "." in number else 0.51 if any(n % 1 for n in shown) else 0
    return any(abs(abs(a - b) - value) <= slack for a in shown for b in shown if a > b)


def _fault(sentence: str, before: str, grounds: Grounds) -> str:
    """Why this sentence can't be sent, or nothing."""
    facts = grounds.facts
    tags = [match[1].lower() for match in _TAG.finditer(sentence)]
    if missing := [tag for tag in tags if tag not in facts]:
        return f"{', '.join(missing)} is not one of the tags you were given"
    for left, right in _PAIR.findall(sentence):
        wins, losses = facts[left.lower()], facts[right.lower()]
        if losses.total or ("won" in wins.how and "not won" not in losses.how):
            return "a record is wins then losses, never wins then games. Use a record tag"
    used = [facts[tag] for tag in tags]
    if used and _MINUTES.search(sentence):
        if not any(re.search(r"plus|minutes", f"{fact.label} {fact.how}") for fact in used):
            return 'these figures are for games he played in. Say that, not "on the floor"'
    bare = _TAG.sub(" ", sentence)
    if _LEAK.search(bare) or "{" in bare or "}" in bare:
        return "send only what the fan should read, with each tag exactly as given"
    if used and not grounds.league and _LEAGUE.search(sentence):
        return "there are no league-wide figures here, so don't rank the Knicks in the league"
    if _SOLE.search(sentence):
        return "this list may be cut short, so don't call it the only one"
    quotes = ["".join(quote) for quote in _QUOTE.findall(sentence)]
    if _SPEECH.search(sentence) and any(quote not in grounds.fan for quote in quotes):
        return "nobody can be quoted"
    if _IMAGINED.search(sentence):
        return ""
    plain = _IDIOM.sub(" ", _SEASON.sub(" ", bare))
    loose = digits(plain) - grounds.figures
    whole = f"{before} {_TAG.sub(lambda m: facts[m[1].lower()].text, sentence)}"
    shown = {abs(float(n)) for n in digits(whole) - loose if "-" not in n.lstrip("-")}
    loose = {n for n in loose if not _proven(n, shown, grounds.figures)}
    results = {n for n in loose if re.search(_RESULT.replace("{0}", re.escape(n)), plain, re.I)}
    # "Your 2 best shooters" counts people. "Scored 2 points" is a result.
    small = {n for n in loose - results if n in {"1", "2", "3", "4", "5"}}
    if unknown := sorted(loose - small - digits(grounds.fan)):
        return f"{', '.join(unknown)} is not a figure you were given. Use a tag or leave it out"
    if results and not _DENIED.search(sentence):
        return f"{', '.join(sorted(results))} is only what the fan said. Don't present it as true"
    return _misplaced(sentence, grounds)


def check(draft: str, grounds: Grounds) -> Checked:
    """Keep the sentences whose figures trace to a fact, and say what was wrong with the rest."""
    kept: list[str] = []
    problems: list[str] = []
    for sentence in _SENTENCE.split(draft.strip()):
        before = kept[-1] if kept else ""
        if fault := _fault(sentence, before, grounds):
            problems.append(fault)
        elif sentence.strip():
            kept.append(_expand(sentence, before, grounds).strip())
    return Checked(without_em_dashes(" ".join(kept)).strip(), tuple(dict.fromkeys(problems)))
