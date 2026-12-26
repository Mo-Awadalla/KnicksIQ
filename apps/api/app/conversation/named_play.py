"""Named sets bind the scorer and action before the model's defensive read can be shown."""

from __future__ import annotations

import json
import re
from typing import Any

from app.conversation.court_reads import Read
from app.conversation.play_state import Play, exposes_instructions
from app.conversation.season_facts import PlayerSeason
from app.conversation.team_talk import garbled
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

_PLAN = (
    "Pick the best scoring play for the named Knick based on the regular-season profile. "
    "Reply with ONLY one flat JSON object from the menu. Copy it exactly except for read. "
    "Turn that cue into a sentence explaining how the scorer finishes. Use the form "
    "'If the defender ..., SCORER can ...'. SCORER is a literal token. Describe only "
    "the defender and SCORER, no names, other players, positions or numbers."
)


def request(context: dict[str, Any]) -> list[dict[str, Any]]:
    # Only selectable actions look like answers. The roster isn't part of the output schema.
    lines = [f"Scorer: {context['target']}"]
    for player, stats in context["regular_season"].items():
        profile = ", ".join(
            f"{key.replace('_', ' ')} {value}" for key, value in stats.items() if value is not None
        )
        lines.append(f"{player}: {profile}")
    if retry := context.get("retry"):
        lines.append(retry)
    lines.append("Choose one:")
    lines.extend(json.dumps(choice) for choice in context["options"])
    return [{"role": "system", "content": _PLAN}, {"role": "user", "content": "\n".join(lines)}]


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


def _profile(player: PlayerSeason) -> dict[str, str | float | None]:
    return {
        "position": player.position,
        "games": player.games,
        "field_goal_attempts": player.fga,
        "three_attempts": player.three_attempts,
        "three_pct": player.metrics.get("three_pct"),
        "points_per_game": player.metrics["points"],
        "assists_per_game": player.metrics["assists"],
        "rebounds_per_game": player.metrics["rebounds"],
    }


def _pop(target: str, passer: str, shooter: bool, guard: bool) -> Read:
    if shooter:
        return Read(
            f"I'd bring {target} out of the corner to screen for {passer}, then have him "
            "pop right back to the corner with his feet set.",
            f"If his man sinks into the lane, {passer} fires it back to {target} for a "
            "catch-and-shoot jumper before the closeout.",
            cue="defender sinks into the lane, leaving the corner shooter",
        )
    if guard:
        return Read(
            f"I'd use a high screen with {target}. As {passer} turns the corner, "
            f"{target} should pop straight back to the top.",
            f"If both defenders follow the dribble, {passer} can pitch it back for a "
            f"{target} jumper. That saves him having to beat a set defender off the bounce.",
            cue="both defenders follow the ball downhill, leaving the top open",
        )
    return Read(
        f"Empty the corner and let {target} screen for {passer} on the wing, then pop wide.",
        f"If {target}'s defender drops, {passer} can throw back for the outside shot. "
        "If the defender flies at the catch, the baseline is clear for a drive.",
        cue="screen defender drops, then has a long closeout on the wing",
    )


def _on_ball(target: str, pick: str, reads: dict[Play, Read]) -> None:
    screen = Play(action="screen", handler=target, screener=pick, coverage="drop")
    reads[screen] = Read(
        f"I'd have {pick} set a high screen for {target} and roll hard to the rim.",
        f"If {pick}'s man backs up to stop the roll, {target} gets a pull-up at the elbow "
        f"before his own defender catches up. If he comes out to {target}, pass to {pick}.",
        cue="screen defender retreats with the roll, conceding the pull-up",
    )
    reads[screen.model_copy(update={"coverage": "switch"})] = Read(
        f"Clear the side and have {pick} screen for {target}. If they switch, "
        f"I'd have {target} drive at {pick}'s defender as he comes out.",
        "Attack before he gets his feet set. If he backs off to protect the rim, pull up.",
        cue="switch onto the scorer before the new defender can get set",
    )


def _closeout(target: str, guard: bool) -> Read:
    if guard:
        return Read(
            f"Run {target} up from the corner and catch on the move above the arc.",
            "If the defender races out to contest the jumper, drive past his outside hip "
            "before he can stop. If help gets to the rim, drop it off to the cutter.",
            cue="chasing defender overcommits to the jumper",
        )
    return Read(
        f"Most of {target}'s shots come from beyond the arc. I'd swing it to him on "
        "the wing and clear the corner.",
        f"On a hard closeout, {target} can show the shot and drive baseline to the rim. "
        "If the defender hangs back, take the jumper.",
        cue="hard closeout to the wing with an empty baseline",
    )


def _cut(target: str, passer: str, outside: bool) -> Read:
    if outside:
        return Read(
            f"I'd use {target}'s outside shot as bait. Have {passer} dribble toward "
            "him on the wing.",
            f"If {target}'s man jumps the pass, {target} can cut backdoor for a "
            "bounce pass and a layup.",
            cue="defender overplays the outside catch",
        )
    return Read(
        f"I'd start {target} on the weak side and send {passer} into the lane.",
        f"If {target}'s man steps up to stop the drive, {target} cuts along the "
        f"baseline for a pass from {passer} at the rim. That also puts him in position "
        "to rebound a miss.",
        cue="helper turns his back on the baseline cutter",
    )


def _sets(
    target: str, roster: dict[str, PlayerSeason], post: bool
) -> tuple[dict[Play, Read], set[str]]:
    player = roster[target]
    guard = player.position == "G"
    outside = player.three_attempts * 2 > player.fga
    reads: dict[Play, Read] = {}
    if post or (not guard and not outside):
        reads[Play(action="post", coverage="man", handler=target)] = Read(
            f"I'd clear a side and get {target} a deep catch on the low block.",
            "If his defender takes away the middle, spin baseline to the rim. "
            "The help has to come all the way across the lane.",
            cue="post defender sits on the middle",
        )
    if post:
        return reads, {"post"}

    others = [n for n in roster if n != target]
    # The roster is ordered by regular-season minutes, which breaks ties.
    rebounder = (
        player.metrics["rebounds"] > 0
        and player.position != "C"
        and all(
            player.metrics["rebounds"] >= mate.metrics["rebounds"]
            for mate in roster.values()
            if mate.position != "C"
        )
    )
    driver = Play(action="drive", coverage="other", handler=target)
    if rebounder:
        reads[driver] = Read(
            f"I'd turn {target}'s rebounding into a head start. On a defensive rebound, "
            "let him push up the middle while the wings sprint to the corners.",
            f"If the last defender fans out to a shooter, {target} can drive straight to "
            "the rim. If he stops the ball, hit the corner.",
            cue="last defender retreats between the rebounder and a corner shooter",
        )
    elif outside:
        reads[driver] = _closeout(target, guard)
    else:
        reads[driver] = Read(
            f"I want {target} catching at the elbow with the corner empty. Show the pass "
            "back out, then drive if his defender reaches for it.",
            "If the help gets to the rim first, stop short for a floater.",
            cue="defender reaches for the pass at the elbow",
        )
    if not others:
        return reads, {"drive", "post"}

    passer = max(others, key=lambda n: roster[n].metrics["assists"])
    pick = max(others, key=lambda n: roster[n].metrics["rebounds"])
    lead = player.metrics["assists"] > 0 and target == max(
        roster, key=lambda n: roster[n].metrics["assists"]
    )
    shooter = player.metrics.get("three_pct", 0) >= 40
    if lead or (guard and not outside):
        _on_ball(target, pick, reads)
    if shooter:
        reads[Play(action="handoff", coverage="man", handler=pick, wing=target)] = Read(
            f"I'd lean on {target}'s outside shooting. Bring him up from the corner for "
            f"a handoff from {pick}.",
            f"If his man trails, {target} can use {pick}'s body to shield the catch and go "
            "straight into his shot. If the defender jumps the handoff, cut to the rim instead.",
            cue="defender trails a shooter coming up from the corner",
        )
    if outside:
        reads[Play(action="offball", coverage="stay", wing=target)] = Read(
            f"I'd keep {target} in the weak-side corner while the ball goes into the post.",
            "His man has to choose. If he stays home, keep the ball inside. If he turns "
            f"to double, fire the pass to {target} for a corner shot before he can recover.",
            cue="corner defender has to decide whether to double the post",
        )
        if guard:
            reads[Play(action="offball", coverage="help", handler=passer, wing=target)] = Read(
                f"I'd put {target} in the weak-side corner and send {passer} down the lane.",
                f"If {target}'s man helps at the rim, have {target} slide up the sideline. "
                f"That opens a passing lane for {passer} and a clean look behind the arc.",
                cue="corner defender helps on the drive, opening a kickout",
            )
    if player.three_attempts:
        reads[Play(action="pop", handler=passer, screener=target, coverage="drop")] = _pop(
            target, passer, shooter, guard
        )
    if not outside:
        reads[Play(action="roll", handler=passer, screener=target, coverage="stay")] = Read(
            f"Have {target} set a screen for {passer} with the corner empty, then roll "
            "straight to the rim.",
            f"If {target}'s man steps up to stop {passer}, the pass goes behind him. "
            "With the other defenders staying outside, there's nobody close to tag the roll.",
            cue="screen defender steps up while the rest stay with the shooters",
        )
    reads[Play(action="cut", handler=passer, wing=target, coverage="other")] = _cut(
        target, passer, outside and not rebounder
    )
    # Give the model a short choice of matchups, not every legal play on the team.
    # A different but legal read still has to match a fully checked assignment.
    if player.position == "C":
        actions = {"post", "roll", "pop"}
    elif rebounder:
        actions = {"drive", "cut"}
    elif lead:
        actions = {"screen", "drive"}
    elif shooter:
        actions = {"handoff", "pop"}
    elif outside and guard:
        actions = {"pop", "offball"}
    elif outside:
        actions = {"cut", "drive", "pop"}
    else:
        actions = {"drive", "cut", "roll"}
    return reads, actions


def options(
    target: str, names: list[str], post: bool, players: tuple[PlayerSeason, ...]
) -> tuple[dict[str, Any], dict[Play, Read]]:
    roster = dict(zip(names, players, strict=True))
    reads, actions = _sets(target, roster, post)
    choices = []
    involved = set()
    for play, read in reads.items():
        if play.action in actions:
            choices.append({**play.model_dump(exclude_defaults=True), "read": read.cue})
            involved.update(play.roles.values())
    return {
        "target": target,
        "regular_season": {name: _profile(roster[name]) for name in names if name in involved},
        "options": choices,
    }, reads


def counter(q: str, prior: Play) -> tuple[Play, str] | None:
    """A defensive adjustment can change the shot without changing the personnel."""
    change = re.fullmatch(
        r"(?:(?:and|but|so) )?(?:(?:what |how about )?(?:if|when) )?"
        r"(?:they|the defense|their defenders|his (?:man|defender|guy)|the double) (?P<move>.+?)"
        r"(?: now what| then what)?",
        q,
    )
    if not change:
        return None
    move, ball = change["move"], prior.handler
    receiver = prior.screener if prior.action in {"pop", "roll"} else prior.wing
    scorer = receiver or ball
    if scorer and prior.action != "defend":
        baseline = move in {"comes from the baseline", "comes baseline"}
        if baseline or re.fullmatch(
            rf"(?:doubles?(?: team)?|traps?|sends? help (?:at|to)) "
            rf"(?:him|the post|{re.escape(normalize_text(scorer))})",
            move,
        ):
            setup = "With the baseline cut off, turn toward the middle. " if baseline else ""
            return Play(action="pass", coverage="blitz", handler=scorer), (
                f"{setup}I'd have {scorer} pass out of the double to the teammate the "
                "second defender left. If the next defender rotates over, swing it again."
            )
    if prior.action not in {"handoff", "offball", "pop", "cut"} or not receiver:
        return None
    if ball and re.fullmatch(
        r"(?:is )?(?:already )?(?:camping|sitting|stays?|waiting) in the (?:lane|paint)", move
    ):
        return Play(action="offball", handler=ball, wing=receiver, coverage="help"), (
            f"I'd keep {receiver} outside instead of cutting into his defender. "
            f"Have {ball} drive at the help and pass to {receiver} in the corner. "
            "If the defender rushes out, attack the closeout."
        )
    if (
        prior.action == "handoff"
        and ball
        and re.fullmatch(r"switch(?:es)?(?: (?:on )?(?:(?:the|that) handoff|it|everything))?", move)
    ):
        return prior.model_copy(update={"coverage": "switch"}), (
            f"On the switch, {ball}'s defender takes {receiver}. "
            f"If he's late, {receiver} can take the shot off the handoff. "
            f"If he jumps out early, I'd have {ball} keep it and drive past him."
        )
    if re.fullmatch(
        r"top ?locks? (?:him|the shooter)|"
        r"(?:takes? away|den(?:y|ies)|covers?|jumps?|shuts? off) "
        r"(?:(?:the )?pass to )?(?:the |that )?corner(?: (?:pass|shot|catch))?",
        move,
    ):
        return Play(action="cut", handler=ball, wing=receiver, coverage="other"), (
            f"I'd have {receiver} fake a move to the corner, then cut behind his man. "
            f"If the defender jumps the passing lane, {ball or 'the ball handler'} can "
            f"bounce a pass to {receiver} on the way to the rim."
        )
    return None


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


def finish(play: Play, reads: dict[Play, Read], explanation: object, names: list[str]) -> str:
    # An unspecified defender on a simple scoring action is compatible with man coverage.
    if play.coverage in {"man", "stay", "other"}:
        coverage = {"drive": "other", "post": "man", "roll": "stay"}.get(play.action)
        if coverage and coverage != play.coverage:
            play = play.model_copy(update={"coverage": coverage})
    read = reads.get(play)
    if not read:
        raise ValueError("Copy one listed matchup's play exactly, including roles and coverage")
    if (
        not isinstance(explanation, str)
        or not re.fullmatch(r"(?:If|When) [^.!?\n\d]{8,220}[.!]?", explanation)
        or exposes_instructions(explanation)
        or garbled(explanation)
        or any(mentions(names, explanation))
        or re.search(r"\b(?!SCORER\b)[A-Z]\w+", explanation[3:])
        or re.search(
            r"\b(?:guard|center|forward|handler|screener|passer|roller|shooter|cutter)\b",
            explanation,
            re.I,
        )
    ):
        return read.answer(play.focus)
    scorer = play.screener if play.action in {"pop", "roll"} else play.wing or play.handler
    assert scorer
    return f"{read.decision} {explanation.replace('SCORER', scorer).rstrip('.!')}."
