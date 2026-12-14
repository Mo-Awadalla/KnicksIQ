from __future__ import annotations

import re
from dataclasses import dataclass

from app.conversation.court_intent import court_intent, requests_counter, switch_advice
from app.conversation.play_state import Play
from app.services.query_operations import normalize_text


@dataclass(frozen=True)
class Read:
    decision: str
    reason: str
    risk: str = ""
    cue: str = ""

    def answer(self, focus: str) -> str:
        if focus == "risk" and self.risk:
            return self.risk
        if focus == "cue" and self.cue:
            return self.cue
        return " ".join(part for part in (self.decision, self.reason) if part)


def _glass(play: Play) -> Read:
    if play.action == "rebound":
        return Read(
            "If the shooting team gets its own miss back, that's an offensive rebound. "
            "They get another shot at scoring.",
            "If the other team gets it, that's a defensive rebound. Now they have the ball.",
        )
    chaser = play.wing or play.handler
    if play.coverage == "crash":
        decision = (
            f"I'd let {chaser or 'the closest player'} go after the miss "
            "if a guard is already back."
        )
    elif chaser:
        decision = f"I'd send {chaser} back as the shot goes up, even if it costs us a rebound."
    else:
        decision = "You need someone back to stop the fast break."
    return Read(
        decision,
        "If everyone chases the miss and the other team gets it, a quick pass up the floor "
        "can start a fast break before the Knicks get back.",
        "Going after the rebound buys a chance at another shot, but it leaves fewer "
        "Knicks back to stop the fast break if the other team gets the miss.",
        "Watch the players above the foul line when the shot goes up. "
        "If they all run toward the rim, nobody is back to stop the break.",
    )


def _defense(play: Play) -> Read | None:
    primary, helper = play.defender or "the on-ball defender", play.helper or "the next defender"
    match play.coverage:
        case "switch":
            return Read(
                "Switching means the defenders trade who they're guarding at the screen.",
                f"Instead of chasing through it, {primary} takes the screener and "
                f"{helper} picks up the ball handler.",
                f"The switch can leave {primary} or {helper} in a mismatch. A smaller guard "
                "can get pinned under the basket, or a big can get beaten off the dribble.",
                f"Watch {primary} and {helper} as the screen arrives. On a switch they point "
                "and trade opponents instead of chasing their original matchups.",
            )
        case "drop":
            big = play.defender or "the big"
            guard = play.helper or "the guard"
            return Read(
                f"I'd keep {big} back near the rim to take away the lob.",
                f"That puts pressure on {guard} to fight over the screen and recover "
                "before the ball handler can pull up.",
                f"If {big} stays deep and {guard} gets stuck on the screen, the opponent "
                "can walk into a pull-up before either defender gets there.",
                f"Watch the gap between {big} and the ball. If the guard can stop and "
                "shoot without a contest, the Knicks need to close that gap earlier.",
            )
        case "zone":
            return Read(
                "I'd mix in zone to crowd the paint for a few trips.",
                "Defenders are covering areas instead of following a single player. "
                "A quick pass to the corner can beat the rotation.",
                "In a zone you don't start with a clear box-out matchup. When the shot goes up, "
                "find an opponent and make contact before turning to look for the rebound.",
            )
        case "blitz":
            return Read(
                f"I'd send {helper} to trap the ball with {primary} as the screen arrives.",
                "The next Knick has to cut off the pass to the screener until the trap breaks.",
                "If the ball gets out early, the screener can catch facing the rim and "
                "force the weak side to give up a shot.",
            )
        case "tag" | "help":
            mover = play.helper or play.defender or "the weak-side defender"
            return Read(
                f"I'd have {mover} step in just long enough to slow the drive or the roll.",
                f"The danger is the pass back to the shooter {mover} left in the corner. "
                "Someone has to rotate out before that pass arrives.",
                f"When {mover} leaves the corner, it's the opponent he was guarding who "
                "gets the open shot. The next defender has to cover that pass.",
            )
        case "man" | "stay" | "attach":
            return Read(
                f"I'd keep {primary} on the main threat rather than ask him to roam.",
                f"That leaves {helper} responsible for help at the rim if the ball gets past him.",
                f"If {primary} leaves his man to help, a quick pass back gives that shooter "
                "room before the defense can recover.",
            )
    return None


def _screen(play: Play) -> Read | None:
    ball, pick, wing = play.handler, play.screener, play.wing
    if play.motion == "reject":
        ball, pick = ball or "the ball handler", pick or "the screener"
        return Read(
            f"Going away from the pick lets {ball} drive if his defender leans toward it.",
            f"If {pick}'s defender steps up, {pick} can slip behind him for a pass. "
            f"If that defender stays with {pick}, keep the ball and attack.",
            f"If neither defender reacts, {ball} hasn't gained an edge.",
        )
    if not ball or not pick:
        return None
    start = f"I'd have {pick} screen for {ball}"
    if play.motion == "rescreen":
        start = f"I'd have {pick} flip the angle and screen again for {ball}"
    if play.second_screener:
        start += f" with {play.second_screener} setting the next screen"
    late = (
        f"If {ball} waits for {pick} to get all the way to the rim, the help can step "
        "across the passing lane. That turns a good look into a turnover."
    )
    if play.coverage == "switch":
        return Read(
            f"{start} and slip inside as they switch.",
            f"Now {pick}'s defender has {ball}. If the smaller defender ends up on {pick}, "
            f"I'd throw it inside before they can switch back.",
            f"If {ball} forces the pass after the defense switches back, the original "
            f"defender can step in front of {pick} and steal it.",
        )
    if play.coverage == "recover":
        return Read(
            f"The mismatch is gone once they switch back. I'd have {pick} slip the screen early.",
            f"{ball} can hit {pick} while the defenders are still trading jobs, "
            "rather than waiting to attack a matchup that isn't there anymore.",
            late,
        )
    if play.coverage == "blitz":
        lane = (
            f"If the defense stays with {wing} outside, {pick} can take it straight to the rim."
            if wing
            else "If a wing steps in, the pass goes to the shooter that wing left."
        )
        return Read(
            f"I'd get the ball to {pick}, the screener. When both defenders trap {ball}, "
            f"{pick} can slip into the middle and catch the release pass on the short roll.",
            lane,
            f"If {ball} picks up the dribble before {pick} gets clear, the trap can take "
            "away the pass and force a turnover.",
        )
    if play.action == "pop":
        if play.coverage == "attach":
            return Read(
                f"{ball} gets more room to drive. {pick} screens and pops outside, "
                f"taking his defender with him.",
                f"{pick} is covered, but his defender can't protect the rim at the same time.",
                f"Forcing the pass to a covered {pick} is the turnover risk. "
                f"I'd have {ball} turn the corner first.",
            )
        if play.coverage == "drop":
            return Read(
                f"{pick} gets the outside shot. I'd have {pick} screen for {ball} "
                "and pop back behind the arc.",
                f"If the big stays inside to protect the rim, {ball} can pass back to "
                f"{pick} before anyone closes out.",
                f"If the big gets back to {pick} early, the pass out can be picked off. "
                f"That's the cue for {ball} to keep the dribble alive.",
            )
    decision = (
        f"I'd have {pick} fake the screen for {ball} and slip toward the rim early."
        if play.motion == "slip"
        else f"{start}, then roll toward the rim."
    )
    if play.coverage in {"tag", "help"} and wing:
        reason = (
            f"If {wing}'s defender steps in to stop {pick}, {ball} can pass out to {wing} "
            f"for the open shot. If he stays home, {pick} is still the roller."
        )
    elif play.coverage == "drop":
        reason = (
            f"With the big backing up, {ball} can stop for a pull-up. If the big steps "
            f"up instead, that's when {ball} can slip a pass to {pick}."
        )
    else:
        reason = (
            f"If the big steps up to stop {ball} and the wings stay with their shooters, "
            f"{ball} can pass to {pick} on the move before the defense recovers."
        )
    return Read(
        decision,
        reason,
        late,
        f"Watch the defender guarding {pick}. If he turns to stop {ball}, "
        f"{pick} can roll behind him for a pass.",
    )


def _off_ball(play: Play) -> Read | None:
    wing = play.wing or "the shooter"
    ball = play.handler or "the ball handler"
    if play.action == "cut":
        return Read(
            f"I'd have {wing} cut behind his defender as soon as that defender turns to help.",
            f"{ball.capitalize() if not play.handler else ball} can pass into the space "
            "behind the help instead of driving into a crowd.",
            "Cut too early and the cutter brings another defender right into the driving lane.",
            f"Watch the defender's head. The moment he loses sight of {wing} to watch the "
            f"ball, {wing} can cut behind his back toward the rim.",
        )
    if play.coverage not in {"stay", "help", "tag"}:
        return None
    attack = f"{ball}'s drive" if play.handler else "the drive"
    if play.coverage == "stay":
        return Read(
            f"I'd keep {wing} in the corner. His defender has to stay outside to contest the shot.",
            f"That means less help against {attack}. If he does leave, a pass "
            f"back to {wing} beats the rotation.",
            f"The pass to {wing} isn't there if his defender stays home. Forcing it "
            "gives that defender a chance to steal it.",
        )
    return Read(
        f"When his defender leaves the corner to help on {attack}, {wing} is open for the pass.",
        f"I'd have {ball} move it before the next defender can get there.",
        f"If {ball} waits too long, the next defender can jump the pass to {wing}.",
    )


def _matchup_read(play: Play, q: str) -> str | None:
    if not (defender := play.defender):
        return None
    wing = play.helper or "another defender"
    if "short roll" in q:
        if re.search(r"\b(?:never|rarely|doesn t|does not|can t)\b.{0,40}\bshort roll\b", q):
            return (
                f"I'd try {defender} on the lead guard. If the wing isn't catching on the "
                f"short roll, {wing} can stay with him without scrambling to cover the middle."
            )
        return (
            f"I'd keep {defender} on the wing if that's who keeps getting the short roll. "
            "That catch opens the rim or the pass to the corner. I'd have the current guard "
            "defender fight over screens instead of sending two and handing the wing that catch."
        )
    return (
        f"I'd move {defender} onto the guard if {wing} can hold up against the wing. "
        "Better ball pressure isn't worth giving the wing an easy catch or drive."
    )


def _show_read(play: Play, q: str) -> str:
    on_ball = play.defender or "the on-ball defender"
    screener_defender = play.helper
    pre_switch = (
        "Moving him early won't help if they call up his new man. "
        if re.search(r"\b(?:new man|swap\w* early|before the screen|pre switch)\b", q)
        else ""
    )
    return (
        f"I'd keep {on_ball} on the ball. {pre_switch}"
        f"Have {on_ball} fight over the screen while {screener_defender} steps out "
        f"to slow the drive. Then {screener_defender} can recover to his man on the roll. "
        "If the pass gets there first, the low defender has to help."
    )


def _offscreen_read(play: Play) -> str:
    receiver = play.wing
    if play.coverage == "deny":
        return (
            f"I'd have {receiver} cut backdoor. His defender is above the screen, so the "
            "guard with the ball can pass behind him before help gets there."
        )
    return (
        f"Have another guard pass to {receiver} coming off the screen. "
        "He can catch on the move against a defender who's chasing, not one who's set."
    )


def project(play: Play, question: str, previous: Play | None) -> str | None:
    q = normalize_text(question)
    intent = court_intent(q)
    if play.action == "offscreen":
        return _offscreen_read(play)
    if play.action == "defend":
        if play.coverage == "matchup":
            return _matchup_read(play, q)
        if play.coverage == "show":
            return _show_read(play, q)
        if (
            play.coverage == "switch"
            and intent not in {"teach", "choice", "assignment", "timing"}
            and (switch_advice(q) or play.focus == "decision")
        ):
            primary = play.defender or "the on-ball defender"
            helper = play.helper or "the screener's defender"
            return (
                f"I'd switch if {helper} can stay with the ball and {primary} can cover "
                "the screener. If it creates a mismatch they can attack, fight through "
                "the screen and keep the matchups."
            )
    focus = "teach" if intent == "teach" else play.focus
    if (play.action == "defend" and intent in {"choice", "assignment", "matchup", "timing"}) or (
        play.action == "balance" and intent == "assignment"
    ):
        return None
    if intent == "beat" and play.handler and play.action == "drive":
        return (
            f"If {play.handler} gets his shoulder past the defender's hip and the defender "
            "is running behind him, he's won that matchup. A second defender can still step "
            "in, so check whether the lane ahead is clear."
        )
    if previous and play.action == "pop" and previous.action == "pop" and "who" in q:
        if play.coverage == "attach":
            return (
                f"{play.handler} benefits. With the big staying outside on {play.screener}, "
                f"{play.handler} gets to drive before another defender can rotate over."
            )
        if play.coverage == "drop":
            return (
                f"{play.screener} gets the outside shot. The big is protecting the rim, "
                f"so {play.handler} can pass back out before the defense recovers."
            )
    if play.action == "defend" and play.coverage == "zone" and "rebound" in q:
        focus = "risk"
    if (
        play.action == "defend"
        and not play.defender
        and not play.helper
        and play.coverage
        in {
            "man",
            "stay",
            "other",
        }
    ):
        return None
    if re.search(r"\b(?:risk|wrong|downside|bad|give up|vulnerable|danger|cost)\b", q):
        focus = "risk"
    elif re.search(r"\b(?:watch|look for|how can i tell|right before)\b", q):
        focus = "cue"
    if focus == "cue" and play.handler and play.action in {"drive", "offball"}:
        return (
            f"Watch {play.handler}'s shoulder against the defender's hip. "
            "Once the defender has to turn and chase instead of sliding sideways, "
            "the ball handler has a step. That's when I'd look for help coming from the wing."
        )
    if focus == "teach":
        if play.action in {"screen", "roll", "pop"}:
            if play.action in {"roll", "pop"}:
                finish = (
                    "A roll means the screener turns toward the basket for a pass. "
                    if play.action == "roll"
                    else "A pop means the screener steps out for a jumper instead of cutting in. "
                )
                return (
                    "A screen is when a teammate gets in a defender's path and holds still. "
                    + finish
                    + f"{play.screener} sets the screen for {play.handler}, then moves to get open."
                )
            return (
                f"A screen is when a teammate gets in a defender's way and holds still. "
                f"If {play.screener} sets one for {play.handler}, the defender has to go "
                f"around {play.screener}, giving {play.handler} a step to drive or shoot."
            )
        if play.action != "rebound" and not (play.action == "defend" and play.coverage == "switch"):
            return None
    if play.action in {"balance", "rebound"}:
        read = _glass(play)
        if previous and previous.action == "balance":
            return read.answer("risk" if previous.coverage == play.coverage else "read")
    elif play.action == "defend":
        read = _defense(play)
    elif play.action in {"screen", "roll", "pop"}:
        read = _screen(play)
    elif play.action in {"drive", "offball", "cut", "pass"} and not play.screener:
        read = _off_ball(play)
    else:
        return None
    if not read:
        return None
    if (
        play.motion == "reject"
        and play.screener
        and re.search(r"\b(?:shot|look|open|benefit\w*|get\w* the ball)\b", q)
    ):
        return read.reason
    if play.action == "drive" and re.search(r"\b(?:rely|dependent|depend|too much)\b", q):
        return (
            f"I'd worry if every good shot needs {play.handler} to beat his man first. "
            + read.answer("read")
        )
    if (
        previous
        and previous.action == "screen"
        and previous.focus == "teach"
        and play.action in {"screen", "roll"}
        and play.screener
        and play.handler
    ):
        return (
            f"After the screen, {play.screener} can roll, meaning he turns and runs "
            f"toward the basket. If both defenders follow {play.handler}, "
            f"{play.handler} can pass to {play.screener} for a layup."
        )
    if previous and play.action in {"drive", "offball", "pass"} and play.coverage == "help":
        if play.handler and play.wing and focus != "risk":
            return (
                f"{play.wing} is open in the corner. His defender left to help on "
                f"{play.handler}, so I'd make that pass before the defense recovers."
            )
    if (
        previous
        and previous.action == play.action
        and previous.coverage == play.coverage
        and previous.roles == play.roles
    ):
        if (
            focus == "read"
            and not requests_counter(q)
            and not re.search(r"\b(?:who|what happens|helps?|leaves?|stays?|covered)\b", q)
        ):
            focus = "cue" if read.cue else "risk"
    return read.answer(focus)
