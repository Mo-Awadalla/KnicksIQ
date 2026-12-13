from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from app.conversation.domain import Exchange
from app.conversation.play_state import Play
from app.services.query_operations import normalize_text

# NBA Rule 10, sections VII and XIV, and Rule 12B, section III.
_LANE = re.compile(
    r"\b(?:defensive (?:3|three) seconds?|camp\w* (?:in|near|under)|"
    r"(?:stay|stand) (?:right )?under the (?:basket|rim) .{0,30}possession)\b"
)
_SCREEN = re.compile(r"\b(?:screen\w*|pick|pick and (?:roll|pop))\b")
_LEGAL = re.compile(
    r"\b(?:legal\w*|illegal\w*|allowed|called for|foul|violation|"
    r"out of bounds|outside (?:the )?(?:baseline|endline)|moving screen)\b"
)


def rule_answer(question: str, history: tuple[Exchange, ...]) -> str | None:
    q = normalize_text(question)
    if re.search(r"\b(?:how many|per game|average|last game|who committed|when did)\b", q):
        return None
    last = history[-1] if history and history[-1].reply.status == "complete" else None
    prior = normalize_text(last.message) if last else ""
    if _LANE.search(q) or (_LANE.search(prior) and "guarding" in q):
        if "actively guarding" in q:
            return (
                "No. The count stops while he's actively guarding an opponent. That means "
                "being in a guarding position within arm's length, not just standing nearby."
            )
        return (
            "Once the offense controls the ball in the frontcourt, a defender can't camp in "
            "the lane for more than three seconds without guarding someone. He can clear the "
            "lane or get into a guarding position within arm's length of an opponent. "
            "A defender guarding the ball handler doesn't have to stay that close."
        )
    if not (_SCREEN.search(q) or (_SCREEN.search(prior) and _LEGAL.search(prior))):
        return None
    if not (
        _LEGAL.search(q)
        or (_LEGAL.search(prior) and re.search(r"\b(?:move\w*|shuffl\w*|sideways|contact)\b", q))
    ):
        return None
    if re.search(r"\b(?:outside|out of bounds|endline)\b", q):
        if re.search(r"\bdefender\b.{0,48}\b(?:runs?|goes|chooses|steps?)\b", q):
            return (
                "No. The defender's route doesn't make an inbounds screen illegal. "
                "The screener still has to give him room to avoid contact and can't slide into him."
            )
        return (
            "No. An offensive player can't step beyond the frontcourt endline to set a screen. "
            "He can screen inbounds before the pass if the defender has room to avoid it."
        )
    return (
        "The same screen rules apply away from the ball. A teammate can set a second screen, "
        "but he has to give a moving defender time and space to avoid contact. "
        "Sliding sideways into the defender's path and making contact risks an offensive foul."
    )


@dataclass(frozen=True)
class Scenario:
    """Keep the fan's actual constraints when one action and one coverage are insufficient."""

    roles: dict[str, str]
    conditions: tuple[str, ...]
    decision: str
    previous_roles: dict[str, str]
    alternatives: tuple[str, ...]

    def names_choice(self, text: str) -> bool:
        if not self.alternatives:
            return True
        answer = f" {normalize_text(text)} "
        return any(f" {normalize_text(name)} " in answer for name in self.alternatives)

    def evidence(self) -> dict[str, Any]:
        return asdict(self)


_SEQUENCE = re.compile(
    r"\b(?:hypothetical\w*|imagine|instead of|rather than|without|even if|while|before|"
    r"after|already|opposite|either|another defender|second screen|off ball screen|"
    r"handoff|dho|stagger\w*|inbound\w*|closeout|posting|post up|offensive glass|"
    r"back screen|top lock\w*|horns|elbow|baseline|flar\w*|weak side|weakside|"
    r"physical\w*|contact|whistle|roam\w*|wide open|shot selection|shot quality|"
    r"man to man|go small|mismatch|when .{1,35} sits)\b"
)


def lineup_choice(q: str) -> bool:
    return " or " in q and bool(
        re.search(
            r"\bat (?:center|the point|(?:point |shooting )?guard|(?:small |power )?forward)\b", q
        )
    )


def scenario(
    question: str, fixed: dict[str, str], previous: Play | None, names: list[str], prior: str
) -> Scenario | None:
    q = normalize_text(question)
    if fixed.get("action") in {"rebound", "balance"} or (
        fixed.get("action") == "pop" and "coverage" in fixed and not _SEQUENCE.search(q)
    ):
        return None
    if not (
        (previous and previous.action == "sequence")
        or lineup_choice(q)
        or _SEQUENCE.search(q)
        or (not fixed and q.count(" and ") > 1)
    ):
        return None
    parts = tuple(filter(None, (s.strip() for s in re.split(r"[?!.;]+\s*", question))))
    if not parts:
        return None
    choice = q if " or " in q else normalize_text(prior) if "still" in q else ""
    alternatives = tuple(name for name in names if f" {normalize_text(name)} " in f" {choice} ")
    return Scenario(
        fixed,
        parts[:-1],
        parts[-1],
        previous.roles if previous else {},
        alternatives if " or " in choice and len(alternatives) == 2 else (),
    )
