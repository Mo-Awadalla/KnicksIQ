"""Open offensive sets: the model chooses the action, never the public wording."""

from __future__ import annotations

import re

from app.conversation.court_reads import project
from app.conversation.play_state import Play
from app.services.player_identity import display_names, known_target, mentions
from app.services.query_operations import normalize_text

# Require a complete request. Extra conditions or another player need the regular
# role and coverage analysis, even when the opening words are identical.
SET_REQUEST = re.compile(
    r"(?:please )?(?:(?:can|could|would) you )?(?:please )?"
    r"(?:(?:draw(?: me)? up|design|suggest|give me|run|call) )?"
    r"(?:a |one )?(?:simple |quick |offensive )?(?P<post>post(?: up)? )?"
    r"(?:play|set) (?:for|featuring) (?P<target>.+?)(?P<block> s post game| in the post)?"
    r"(?: please)?"
)

PLAN = (
    "Pick the scoring play that best fits the target. Copy exactly one of the options as "
    "one JSON object. No lists, explanations or extra keys."
)


def missing_play_target(message: str, names: list[str], season: str) -> str | None:
    """Check the intended scorer, not a player on the opposing offense."""
    if not names:
        return None
    q = normalize_text(message)
    request = SET_REQUEST.fullmatch(q) or re.match(
        r"^(?:post up|run through|get) (?P<target>.+)", q
    )
    if not request:
        return None
    target = request["target"]
    match = next(mentions(names, target), None)
    if match and match.start == 0 and match.choices:
        if len(match.choices) > 1:
            return "Which player do you mean: " + " or ".join(match.choices) + "?"
    elif player := known_target(target):
        return (
            f"I don't see any regular-season minutes for {player} with the Knicks in {season}. "
            f"Want a play for {display_names(names)[0]} instead?"
        )
    return None


def options(target: str, names: list[str], post: bool) -> list[dict[str, str]]:
    choices = [{"action": "post", "handler": target}]
    if post:
        return choices
    choices.append({"action": "drive", "handler": target})
    if handler := next((n for n in names if n != target), None):
        choices.extend(
            [
                {"action": "cut", "handler": handler, "wing": target},
                {"action": "roll", "handler": handler, "screener": target},
                {"action": "pop", "handler": handler, "screener": target, "coverage": "drop"},
            ]
        )
    return choices


def target_for(q: str, names: list[str]) -> tuple[str, dict[str, str]] | None:
    request = SET_REQUEST.fullmatch(q)
    if not request:
        return None
    for name in names:
        if normalize_text(name) == request["target"]:
            fixed = {"action": "post"} if request["post"] or request["block"] else {}
            return name, fixed
    return None


def finish(play: Play, target: str, question: str) -> str:
    if play.focus != "read" or play.motion != "normal" or play.second_screener:
        raise ValueError("Choose a simple scoring action, without modifiers")
    if play.action in {"post", "drive"} and play.roles == {"handler": target}:
        if play.coverage not in {"other", "man", "stay"}:
            raise ValueError("Omit coverage on a post or drive")
        if play.action == "post":
            return (
                f"I'd get {target} the ball on the low block and clear that side. "
                "If his defender takes away the middle, he can spin baseline toward the rim. "
                "If help comes across, I'd have him pass out to the open shooter."
            )
        return (
            f"I'd clear a side for {target} and have him drive from the wing. "
            "If he gets past his man, go straight to the rim. If the weak-side defender "
            "steps over, skip the ball to the opposite corner."
        )
    if (
        (play.action == "cut" and play.wing == target and not play.screener)
        or (play.action in {"roll", "screen", "pop"} and play.screener == target and not play.wing)
    ) and play.coverage in {"other", "man", "stay", "drop"}:
        if answer := project(play, question, None):
            return answer
    raise ValueError(f"Use {target} as the driver, post scorer, cutter or screener")
