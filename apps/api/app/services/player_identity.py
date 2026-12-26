"""Exact player mentions within a supplied season, roster or stat sheet."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from functools import lru_cache
from typing import NamedTuple

from app.services.query_operations import normalize_text

NICKNAMES = {
    "kat": "Karl-Anthony Towns",
    "karl towns": "Karl-Anthony Towns",
    "mitch": "Mitchell Robinson",
    "deuce": "Miles McBride",
    "jb": "Jalen Brunson",
    "og": "OG Anunoby",
}
_KNOWN_NAMES = NICKNAMES | {normalize_text(name): name for name in NICKNAMES.values()}
_SUFFIX = re.compile(r" (?:Jr\.?|Sr\.?|II|III|IV|V)$", re.I)
_WORD = re.compile(r"[^\W_\u02bc]+")


def _surname(name: str) -> str:
    return _SUFFIX.sub("", name).rsplit(" ", 1)[-1]


def display_names(names: list[str]) -> list[str]:
    """Keep roster order. Shorten only when the surname identifies one teammate."""
    short = [_surname(name) for name in names]
    counts = Counter(map(normalize_text, short))
    return [
        label if counts[normalize_text(label)] == 1 else name
        for name, label in zip(names, short, strict=True)
    ]


def player_aliases(name: str) -> set[str]:
    full = normalize_text(name)
    surname = normalize_text(_surname(name))
    aliases = {full, surname, normalize_text(_SUFFIX.sub("", name))}
    if " " in name:
        aliases.add(f"{full[0]} {surname}")
    aliases.update(alias for alias, target in NICKNAMES.items() if target == name)
    return aliases


class Mention(NamedTuple):
    start: int
    end: int
    choices: tuple[str, ...]


@lru_cache(maxsize=32)
def _index(names: tuple[str, ...]) -> tuple[dict[str, tuple[str, ...]], int]:
    # Only cache public roster names, never question text or private session state.
    aliases: dict[str, list[str]] = defaultdict(list)
    for name in names:
        variants = player_aliases(name)
        first = normalize_text(name.partition(" ")[0])
        if " " in name and len(first) > 1:
            variants.add(first)
        for alias in variants:
            aliases[alias].append(name)
    # Reserve absent players' nicknames and full names. Otherwise "Mitchell Robinson"
    # can silently become Duncan Robinson when only Duncan played that season.
    for alias, target in NICKNAMES.items():
        aliases[alias] = aliases[normalize_text(target)]
    return {key: tuple(values) for key, values in aliases.items()}, max(
        len(key.split()) for key in aliases
    )


def known_target(text: str) -> str | None:
    """Only an explicit full name or nickname, never a guessed absent surname."""
    target = normalize_text(text) + " "
    for alias, name in _KNOWN_NAMES.items():
        if target.startswith(alias + " "):
            return name
    return None


def mentions(names: Iterable[str], text: str) -> Iterator[Mention]:
    """Match the longest name at each position, consuming its shorter aliases."""
    index, width = _index(tuple(names))
    tokens = list(_WORD.finditer(text))
    words = [normalize_text(token.group()) for token in tokens]
    start = 0
    while start < len(words):
        for end in range(min(start + width, len(words)), start, -1):
            choices = index.get(" ".join(words[start:end]))
            if choices is not None:
                # An empty match reserves an explicit absent name against typo correction.
                yield Mention(tokens[start].start(), tokens[end - 1].end(), choices)
                start = end
                break
        else:
            start += 1


def named_players(names: Iterable[str], text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(m.choices[0] for m in mentions(names, text) if len(m.choices) == 1))


class PlayerSelection(NamedTuple):
    ids: list[int]
    ambiguous: list[str]
    missing: str | None = None


def player_ids(
    players: Iterable[tuple[int, str]], text: str, *, knicks: set[int] | None = None
) -> PlayerSelection:
    roster = dict(players)
    ids = {name: key for key, name in roster.items()}
    resolved: set[int] = set()
    ambiguous: set[str] = set()
    for match in mentions(roster.values(), text):
        if not match.choices:
            return PlayerSelection([], [], known_target(text[match.start : match.end]))
        if len(match.choices) == 1:
            resolved.add(ids[match.choices[0]])
            continue
        # Only a shared surname can default to the release's sole Knick.
        # A shared first name or initial still needs clarification.
        said = normalize_text(text[match.start : match.end])
        if knicks and all(normalize_text(_surname(n)) == said for n in match.choices):
            home = [key for key in knicks if roster[key] in match.choices]
            if len(home) == 1:
                resolved.add(home[0])
                continue
        ambiguous.update(match.choices)
    return PlayerSelection(sorted(resolved), sorted(ambiguous))
