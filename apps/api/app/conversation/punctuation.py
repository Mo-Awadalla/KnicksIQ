"""Replies never contain an em dash, whoever or whatever wrote them."""

from __future__ import annotations

import re

_DASH = r"(?:[\u2014\u2015]|(?<=\s)(?:\u2013|--)(?=\s))"
_RANGE = re.compile(r"(?<=\d)[\u2014\u2015](?=\d)")
_AT_START = re.compile(r"(^|\n)[ \t]*[\u2014\u2015][ \t]*")
_AFTER_MARK = re.compile(rf"([.,;:!?])[ \t]*{_DASH}[ \t]*")
_AFTER_OPEN = re.compile(rf"([(\[])[ \t]*{_DASH}[ \t]*")
_BEFORE_MARK = re.compile(rf"[ \t]*{_DASH}[ \t]*(?=[.,;:!?)\]])")
_BEFORE_BREAK = re.compile(rf"[ \t]*{_DASH}[ \t]*(?=\n|$)")
_BETWEEN = re.compile(rf"[ \t]*{_DASH}[ \t]*")


def without_em_dashes(text: str) -> str:
    text = _RANGE.sub("-", text)
    text = _AT_START.sub(r"\1", text)
    text = _AFTER_OPEN.sub(r"\1", text)
    text = _AFTER_MARK.sub(r"\1 ", text)
    text = _BEFORE_MARK.sub("", text)
    text = _BEFORE_BREAK.sub(",", text)
    return _BETWEEN.sub(", ", text)
