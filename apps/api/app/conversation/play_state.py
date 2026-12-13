from __future__ import annotations

import json
import re
from typing import Any, Literal

from app.services.query_operations import normalize_text
from pydantic import BaseModel, ConfigDict, Field


class Play(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    action: Literal[
        "screen",
        "drive",
        "roll",
        "pop",
        "cut",
        "post",
        "handoff",
        "pass",
        "shoot",
        "rebound",
        "balance",
        "lineup",
        "defend",
        "transition",
        "inbound",
        "offball",
        "sequence",
        "other",
    ]
    coverage: Literal[
        "help",
        "stay",
        "tag",
        "attach",
        "drop",
        "switch",
        "recover",
        "blitz",
        "zone",
        "man",
        "retreat",
        "crash",
        "both",
        "other",
    ]
    focus: Literal["read", "teach", "cue", "risk", "decision"] = "read"
    motion: Literal["normal", "reject", "slip", "rescreen"] = "normal"
    handler: str | None = Field(None, min_length=1, max_length=80)
    screener: str | None = Field(None, min_length=1, max_length=80)
    second_screener: str | None = Field(None, min_length=1, max_length=80)
    helper: str | None = Field(None, min_length=1, max_length=80)
    wing: str | None = Field(None, min_length=1, max_length=80)
    defender: str | None = Field(None, min_length=1, max_length=80)

    @property
    def roles(self) -> dict[str, str]:
        return {
            key: name
            for key in ("handler", "screener", "second_screener", "wing", "defender", "helper")
            if (name := getattr(self, key))
        }

    def constraints(self) -> list[str]:
        facts = []
        if self.action == "defend":
            facts.append(
                "The opponent has the ball. All shooters, cutters and passers are opponents. "
                "Only Knicks defenders can rotate to help, recover or box out."
            )
            if self.defender:
                facts.append(f"{self.defender} has the primary defensive assignment.")
            if self.helper:
                facts.append(f"{self.helper} is the help defender, not the primary defender.")
            return facts
        if self.second_screener:
            facts.append(f"{self.second_screener} sets the secondary screen, not the primary.")
        if self.handler:
            facts.append(f"{self.handler} has the ball until a pass or handoff is described.")
        if self.screener and self.handler:
            facts.append(
                f"The on-ball defender guards {self.handler}. The screener's defender "
                f"guards {self.screener}. They are different opponents."
            )
            if self.coverage == "switch":
                facts.append(
                    f"After the switch, {self.screener}'s original defender guards "
                    f"{self.handler}. The original on-ball defender now has {self.screener}."
                )
            if self.coverage == "blitz":
                facts.append(f"Both defenders trap {self.handler}. {self.screener} is the release.")
        if self.coverage in {"help", "tag"} and self.wing:
            facts.append(
                f"{self.wing}'s defender is the helper. That leaves {self.wing}, "
                "not the helper, available for a pass."
            )
        if self.coverage == "stay" and self.wing:
            facts.append(
                f"{self.wing}'s defender stays with him, not in the paint. "
                f"{self.wing} is covered but there is less help against the drive."
            )
        return facts


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    assignments: bool
    consequence: bool
    answers_question: bool
    primary: str | None = None
    helper: str | None = None
    handler: str | None = None
    screener: str | None = None
    spacer: str | None = None
    left_open: bool | None = None

    def supports(self, play: Play) -> bool:
        if not (self.assignments and self.consequence and self.answers_question):
            return False
        if play.action == "defend":
            return self.primary == play.defender and self.helper == play.helper
        if play.wing and play.coverage in {"stay", "help", "tag"}:
            return self.spacer == play.wing and self.left_open is (play.coverage != "stay")
        return True


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate field")
    return obj


def flat_object(raw: str) -> dict[str, Any]:
    if len(raw) > 1024 or raw.count("{") != 1 or "[" in raw:
        raise ValueError("Expected one flat object")
    data = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(data, dict):
        raise ValueError("Expected an object")
    return data


_SWITCH_PLAY = re.compile(
    r"\b(?:instead|another (?:play|option)|different (?:look|play)|swap|reverse|flip|"
    r"new play|what about|try|rather than|sets? (?:the |a )?screen for)\b"
)


def requests_counter(question: str) -> bool:
    q = normalize_text(question)
    change = re.search(
        r"\b(?:adjust(?:ment)?|counter(?:move)?|change (?:it|things|the play)|"
        r"open (?:it|things|the floor) up|different (?:play|action)|"
        r"what (?:else|would you do instead)|another (?:play|option))\b",
        q,
    )
    return change is not None and court_intent(q) != "timing"


def court_intent(q: str) -> Literal["teach", "beat", "choice", "assignment", "timing", "read"]:
    if re.search(
        r"\bhow long\b.*\b(?:wait|before|give)\b.*\b(?:change|adjust|switch)\w*\b",
        q,
    ):
        return "timing"
    if re.search(r"\b(?:different|same) (?:rule|role|job)\b", q):
        return "assignment"
    if re.search(
        r"\b(?:why not|what (?:is|s) the alternative|"
        r"(?:what|which) (?:defensive )?(?:coverage|scheme) would)\b",
        q,
    ):
        return "choice"
    if re.search(r"\b(?:how|when)\b.*\b(?:defender|man|guard)\b.*\b(?:beat|beaten)\b", q):
        return "beat"
    if re.search(
        r"\b(?:what (?:does|do) .+ mean|what (?:is|s) (?:a|an|the) "
        r"(?:pick|screen|roll|pop|switch|drop|blitz|zone|help|rebound)\w*)\b",
        q,
    ):
        return "teach"
    return "read"


def opponent_attack(q: str) -> bool:
    return bool(re.search(r"\bplay\b.*\bbeat(?:s|ing) us\b", q))


_KNICKS_BALL = re.compile(
    r"\b(?:knicks ball|our ball|our possession|we (?:have|get) the ball|"
    r"we (?:get|got) (?:a|the) stop|(?:we|the knicks) (?:attack|run (?:our|the) offense))\b"
)


def _condition(q: str, trigger: str, yes: str, no: str) -> str | None:
    match = re.search(rf"\b(?:{trigger})\b", q)
    if not match:
        return None
    prefix = q[: match.start()].rstrip()
    negative = re.search(
        r"\b(?:not|never|without|won t|can t|doesn t|don t|isn t|hasn t)(?: \w+){0,2}$",
        prefix,
    )
    return no if negative else yes


def _assignments(q: str, names: list[str]) -> dict[str, str]:
    roles: dict[str, str] = {}
    for label in names:
        player = rf"\b{re.escape(normalize_text(label))}\b"
        if re.search(player + r" (?:guards?|defends?|covers?) (?:the|their|that)\b", q):
            roles.update(action="defend", defender=label)
        if re.search(player + r" (?:drops?|plays? (?:deep )?drop)\b", q):
            roles.update(action="defend", coverage="drop", defender=label)
        if re.search(player + r" (?:hedges?|shows? high)\b", q):
            roles.update(action="defend", defender=label)
        if re.search(player + r" (?:help(?:ing|s)? (?:inside|off|at|from)|fights? over)\b", q):
            roles.update(action="defend", helper=label)
        if (
            re.search(r"\b(?:helps? on|blitz|trap) " + player, q)
            or re.search(player + r" (?:as (?:the )?ball handler|handles|has the ball)\b", q)
            or re.search(r"\b(?:run (?:the|our) offense|play) through " + player, q)
        ):
            roles["handler"] = label
        if re.search(player + r" (?:work |move )?off the ball\b", q) or re.search(
            r"\bget " + player + r" off the ball\b", q
        ):
            roles["wing"] = label
        if re.search(player + r" (?:rolling|sets? (?:the |a )?screen)\b", q):
            roles["screener"] = label
    if roles.get("action") == "defend":
        for role in ("handler", "screener", "wing"):
            roles.pop(role, None)
    return roles


def locked_fields(question: str, prior: Play | None, names: list[str]) -> dict[str, str]:
    q = normalize_text(question)
    explicit = _assignments(q, names)
    if explicit.get("action") == "defend":
        return explicit
    if re.search(
        r"\b(?:we|our (?:guard|big|center)|the knicks) (?:defend|guard|ice|hedge|switch|trap)\b"
        r"|\b(?:defend|guard|cover|stop)(?:ing)? (?:the |a |their )?"
        r"pick (?:and |n )?(?:roll|pop)\b",
        q,
    ):
        return {"action": "defend"}
    help_choice = _condition(
        q,
        r"helps? (?:on|off)|leaves? (?:him|the corner|his man)|"
        r"rotates? off|roams?",
        "help",
        "stay",
    )
    intent = court_intent(q)
    if prior and prior.action == "defend" and not explicit and not _KNICKS_BALL.search(q):
        if help_choice:
            return {"action": "defend", "coverage": help_choice, **prior.roles}
        if prior.coverage == "zone" and "rebound" in q:
            return {"action": "defend", "coverage": "zone"}
        if intent == "timing":
            return {"action": "defend", "coverage": prior.coverage, **prior.roles}
        if intent == "choice" or requests_counter(question):
            return {"action": "defend"}
    if intent == "timing" and opponent_attack(q):
        return {"action": "defend"}
    fixed: dict[str, str] = {}
    if re.search(r"\b(?:reject|refuse|decline|turn down)\w* (?:the |a )?screen\b", q):
        fixed.update(action="screen", motion="reject")
    elif screen := re.search(r"\bpick (?:and |n )?(pop|roll)\b", q):
        fixed["action"] = screen.group(1)
    elif "offensive rebound" in q and "defensive rebound" in q:
        return {"action": "rebound", "coverage": "both"}
    elif (
        prior
        and prior.action in {"rebound", "balance"}
        and (
            intent == "assignment"
            or re.search(r"\b(?:chase|miss|glass|crash|retreat|second chance|get back)\w*\b", q)
        )
    ):
        fixed["action"] = "balance"
        if intent == "assignment":
            for name in names:
                if re.search(
                    rf"\bgive {re.escape(normalize_text(name))} "
                    r"(?:a |the )?(?:different|same) (?:rule|job|role)\b",
                    q,
                ):
                    fixed["wing"] = name
                    break
        return fixed
    pop_coverage = _condition(
        q, r"stays? attached|refuses? to leave|sticks? with|follows? out", "attach", "drop"
    ) or _condition(q, r"sags?|drops?|stays? in the paint", "drop", "attach")
    if prior and not requests_counter(question):
        if intent == "beat" and prior.action == "drive" and prior.handler:
            fixed.update(action="drive", handler=prior.handler)
        if prior.action in {"pop", "roll", "screen", "handoff"} and (
            pop_coverage
            or re.search(
                r"\b(?:same|exact|their|defenders?|coverage|switch\w*|recover\w*|benefits?|risk)\b",
                q,
            )
        ):
            fixed.setdefault("action", prior.action)
            fixed.update({k: v for k, v in prior.roles.items() if v not in explicit.values()})
        if prior.coverage == "switch" and "switch back" in q and prior.screener:
            fixed["coverage"] = "recover"
        if prior.wing and prior.action in {"offball", "drive", "pass"} and help_choice:
            fixed.update(wing=prior.wing, coverage=help_choice)
    if fixed.get("action") == "pop" and pop_coverage:
        fixed["coverage"] = pop_coverage
    if _condition(q, r"switch(?:es|ing)? (?:onto|the|everything)", "switch", ""):
        fixed["coverage"] = "switch"
    return fixed | explicit


def verified_play(
    raw: str, names: list[str], fixed: dict[str, str], question: str, prior: Play | None
) -> Play:
    supplied = flat_object(raw)
    if supplied.get("action") == "sequence":
        raise ValueError("Only the server can bind a sequence")
    if any(k in supplied and supplied[k] != value for k, value in fixed.items()):
        raise ValueError("Do not replace locked fields")
    play = Play.model_validate({**fixed, **supplied})
    roles = play.roles
    if len(set(roles.values())) != len(roles) or not set(roles.values()).issubset(names):
        raise ValueError("Assign distinct players by exact roster name")
    if play.action in {"roll", "pop", "screen"} and not (play.handler and play.screener):
        raise ValueError("Name both handler and screener")
    if play.action == "drive" and not play.handler:
        raise ValueError("Name the driver")
    if play.motion != "normal" and play.action not in {"roll", "screen", "pop"}:
        raise ValueError("Motion modifies a screen, roll or pop only")
    if play.action == "cut" and not play.wing:
        raise ValueError("Name the cutter in wing")
    if play.action == "defend" and play.coverage in {"crash", "retreat", "both"}:
        raise ValueError("Use defensive coverage, not a rebounding choice")
    if play.second_screener and not play.screener:
        raise ValueError("Name the primary screener too")
    if play.action == "defend" and (play.handler or play.screener or play.wing):
        raise ValueError("On defense use only defender and helper, never offensive roles")
    if play.action != "defend" and (play.defender or play.helper):
        raise ValueError("Omit defender on Knicks offense; all opposing defenders are implicit")
    if play.coverage in {"help", "tag"} and play.action != "defend" and not play.wing:
        raise ValueError("Supply wing: the Knick whose opponent leaves to help")
    if play.action == "pop" and play.coverage not in {"drop", "attach", "switch", "blitz"}:
        raise ValueError("Use attach for following the pop, drop for protecting the lane")
    if play.action == "balance" and play.coverage not in {"retreat", "crash"}:
        raise ValueError("For balance choose retreat or crash, not both")
    if (play.action == "rebound") != (play.coverage == "both"):
        raise ValueError("Reserve both for classifying an offensive versus defensive rebound")
    q = normalize_text(question)
    if prior and requests_counter(question) and prior.action == "defend":
        if play.action == "defend" and (
            play.coverage == prior.coverage != "other" and play.roles == prior.roles
        ):
            raise ValueError("Change how the Knicks defend the action, not whose ball it is")
    elif prior and requests_counter(question):
        same_outlet = (
            play.coverage in {"help", "tag"}
            and prior.coverage in {"help", "tag"}
            and play.handler == prior.handler
            and play.wing == prior.wing
            and play.action in {"drive", "pass"}
            and prior.action in {"drive", "pass"}
        )
        new_screen = (play.screener and play.screener != prior.screener) or (
            play.second_screener and play.second_screener != prior.second_screener
        )
        if not new_screen and (
            same_outlet or (play.action, play.coverage) == (prior.action, prior.coverage)
        ):
            raise ValueError("Change the action, not the label on the same pass")
    elif prior and not _SWITCH_PLAY.search(q):
        if (
            play.action == prior.action
            and play.action not in {"lineup", "defend", "other"}
            and (
                play.action != "balance"
                or (play.coverage == prior.coverage and court_intent(q) != "assignment")
            )
        ):
            if any(
                roles.get(k) != v and k not in fixed and v not in fixed.values()
                for k, v in prior.roles.items()
            ):
                raise ValueError("Preserve the previous assignments")
    return play


def exposes_instructions(text: str) -> bool:
    lower = text.lower()
    return not text.strip() or any(
        mark in lower
        for mark in (
            "{",
            "}",
            "```",
            "verified play",
            "verified coverage",
            "coverage says",
            "play state",
            "locked_fields",
            "retreat balance",
            "retreat coverage",
        )
    )
