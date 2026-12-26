"""Open offensive sets: the model chooses the action, never the public wording."""

from __future__ import annotations

import re

from app.conversation.court_reads import project
from app.conversation.play_state import Play
from app.conversation.season_facts import PlayerSeason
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


def options(
    target: str, names: list[str], post: bool, player: PlayerSeason
) -> list[dict[str, str]]:
    if post:
        return [{"action": "post", "handler": target}]
    choices = [{"action": "drive", "handler": target}]
    perimeter = player.three_attempts > player.fga / 2
    if not perimeter and player.position != "G":
        choices.append({"action": "post", "handler": target})
    if handler := next((n for n in names if n != target), None):
        choices.append({"action": "cut", "handler": handler, "wing": target})
        if perimeter:
            choices.append({"action": "offball", "coverage": "stay", "wing": target})
        else:
            choices.append({"action": "roll", "handler": handler, "screener": target})
        if player.three_attempts:
            choices.append(
                {"action": "pop", "handler": handler, "screener": target, "coverage": "drop"}
            )
    return choices


def named_screen(q: str, names: list[str], previous: Play | None) -> tuple[Play, str] | None:
    """When the fan gave both assignments, a planner must not reverse them."""
    if previous and previous.action == "offscreen" and previous.screener and "switch" in q:
        if not any(f" {normalize_text(n)} " in f" {q} " for n in names):
            return previous.model_copy(update={"coverage": "switch"}), (
                f"If they switch, have {previous.screener} slip to the rim. "
                f"If the switch comes late, {previous.wing} can still catch and shoot."
            )
    match = re.search(r"\b(?:off|around) (?:a |the )?(?:screen|pick) (?:from|by) ", q)
    if not match:
        return None
    before = re.sub(r"(?: a shot| a look| coming| running)? $", "", q[: match.start()])
    after = q[match.end() :]
    wing = next((n for n in names if (" " + before).endswith(" " + normalize_text(n))), None)
    pick = next((n for n in names if (after + " ").startswith(normalize_text(n) + " ")), None)
    if not wing or not pick or wing == pick:
        return None
    return Play(action="offscreen", wing=wing, screener=pick, coverage="other"), (
        f"I'd have {pick} screen for {wing} on the weak side. "
        f"Have {wing} curl to the elbow for a catch and shoot jumper. "
        "If the defender jumps the screen, cut backdoor for the pass."
    )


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
        (play.action in {"cut", "offball"} and play.wing == target and not play.screener)
        or (play.action in {"roll", "screen", "pop"} and play.screener == target and not play.wing)
    ) and play.coverage in {"other", "man", "stay", "drop"}:
        if answer := project(play, question, None):
            return answer
    raise ValueError(f"Use {target} as the driver, post scorer, cutter or screener")
