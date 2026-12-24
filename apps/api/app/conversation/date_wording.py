"""Write a fan's short dates in the full form that every scope parser reads."""

from __future__ import annotations

import calendar
import re

_MONTHS = {name[:3].lower(): name for name in calendar.month_name if name}
_ANY_MONTH = "|".join(name for name in calendar.month_name if name)
_SHORT = "jan|feb|mar|apr|may|jun|jul|aug|sept?|oct|nov|dec"
_BOUND = r"through|thru|until|till|up (?:to|until)|as of|by|since|before|after|from|to|on"

_MONTH_DAY = re.compile(
    rf"\b({_ANY_MONTH}|{_SHORT})\b\.?[\s-]+(\d{{1,2}})(?:st|nd|rd|th)?\b(?![-/:.]\d)", re.I
)
_SLASHED = re.compile(
    rf"\b({_BOUND})\s+(1[0-2]|0?[1-9])/(3[01]|[12]\d|0?[1-9])(?:/(20\d{{2}}))?\b(?!/)", re.I
)
_MONTH_ONLY = re.compile(
    r"\b(in|during|since|through|thru|until|from|to|and) "
    r"(jan|feb|apr|aug|sept?|oct|nov|dec)\b\.?",
    re.I,
)
_THROUGH = re.compile(
    r"\b(?:thru|until|till|up (?:to|until)|as of|by)\s+"
    rf"(?=(?:{_ANY_MONTH})\b|20\d{{2}}-\d{{2}}-\d{{2}})",
    re.I,
)


def _slashed(match: re.Match[str]) -> str:
    year = f", {match[4]}" if match[4] else ""
    return f"{match[1]} {calendar.month_name[int(match[2])]} {int(match[3])}{year}"


def spell_out_dates(question: str) -> str:
    text = _SLASHED.sub(_slashed, question)
    text = _MONTH_DAY.sub(lambda m: f"{_MONTHS[m[1][:3].lower()]} {m[2]}", text)
    text = _MONTH_ONLY.sub(lambda m: f"{m[1]} {_MONTHS[m[2][:3].lower()]}", text)
    return _THROUGH.sub("through ", text)
