from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any, Literal

from app.conversation.basketball import compares_total_to_average, roster_aliases
from app.conversation.domain import Exchange
from app.conversation.play_state import Play
from app.services.query_operations import normalize_text

_Rule = Literal["lane", "screen", "charge", "clock", "fouls", "field_goals"]
_LEGAL = re.compile(r"\b(?:legal\w*|illegal\w*|allowed|called for|foul\w*|violation\w*|rules?)\b")
_ARCHIVE = re.compile(
    r"\b(?:per game|average|game logs?|last (?:game|night|season)|who (?:committed|drew|called)|"
    r"how many\b.{0,60}\b(?:did|were|was)\b.{0,45}\b(?:charge|foul|reset|shot|clock)\w*\b|"
    r"(?:which|when|why|how) (?:did|was|were)\b.{0,55}\b(?:whistled|called|charged)\b|"
    r"(?:who|when|how many .{1,40}) (?:did|had|got|were|was) .{1,40}"
    r"(?:called|commit(?:ted)?|against|season|game|playoffs)|"
    r"how many .{1,40}\b(?:violations|fouls|calls)\b.{0,40}\b(?:commit|called|whistled)|"
    r"\b(?:on|from) \d{4} \d{1,2} \d{1,2}\b|"
    r"\b(?:january|february|march|april|may|june|july|august|september|october|"
    r"november|december) \d{1,2}\b)\b"
)
_LEAGUE = re.compile(r"\b(?:ncaa|fiba|wnba|college|high school|euroleague)\b")
_LANE_RULE = re.compile(r"\bdefensive (?:3|three) seconds?\b")
_LANE_AREA = re.compile(
    r"\b(?:(?:in|outside) (?:the )?(?:paint|lane|key)|under the (?:basket|rim|hoop))\b"
)
_LANE_STAY = re.compile(r"\b(?:camp\w*|stand\w*|stay\w*|sit\w*|wait\w*|park\w*)\b")
_SCREEN = re.compile(r"\b(?:screen(?:s|er|ing)?|(?:a|the) pick|pick and (?:roll|pop))\b")
_SCREEN_EDGE = re.compile(r"\b(?:out of bounds|(?:outside|beyond) (?:the )?(?:baseline|endline))\b")
_CHARGE = re.compile(r"\b(?:a charge|charges|charging fouls?|blocking fouls?|block charge)\b")
_CHARGE_COMPARE = re.compile(
    r"\b(?:charg(?:e|ing)\b.{0,65}\bblock(?:ing)?|block(?:ing)?\b.{0,65}\bcharg(?:e|ing))\b"
)
_BONUS = re.compile(r"\b(?:bonus|team foul limits?)\b")
_CONTACT = re.compile(
    r"\b(?:off (?:the )?ball|away from (?:the )?(?:ball|play)|bumps?|contact|"
    r"push(?:es|ed)?|holds?|grabs?|non shooting)\b"
)
_FREE_THROWS = re.compile(r"\b(?:free throws?|foul shots?|shoots? foul shots?)\b")
_SHOT_CLOCK = re.compile(r"\bshot clock\b")
_CLOCK_RESET = re.compile(r"\b(?:reset\w*|start\w* (?:over|again)|(?:fresh|new) (?:shot )?clock)\b")
_CLOCK_REBOUND = re.compile(r"\b(?:rebound\w*|own miss\w*|rim|tip\w*|backboard|air ?ball\w*)\b")
_CLOCK_MECHANICS = re.compile(
    r"\b(?:start\w* (?:with|at)|violations?|what happens .{0,35}expires?|"
    r"how many seconds|what (?:is|s) (?:the|a) shot clock|how (?:does|do) .{0,30}clock work|"
    r"(?:when|have to|must|need to) shoot|before (?:we|they|you) shoot)\b"
)
_FG_TERM = re.compile(r"\b(?:fg(?:m|a)?|field goals?|makes and attempts)\b")
_READ_NOTATION = re.compile(
    r"\b(?:mean\w*|read|interpret|stand(?:s)? for|what am i (?:looking at|seeing)|"
    r"what (?:is|are) (?:an? |the )?(?:fg(?:m|a)?|field goals?)|"
    r"what (?:is|s) (?:the )?difference)\b"
)
_FG_THREES = re.compile(r"\b(?:threes|3s|3 pointers?|three pointers?)\b")
_FG_EXAMPLE = re.compile(r"\b(\d{1,3})\s*(?:-\s*(?:for\s*-\s*)?|[−–—/]|of|for)\s*(\d{1,3})\b")
_FOLLOWUP = re.compile(
    r"^(?:and |but |so )?(?:what (?:if|about|does|is|are)|which|even if|does|would|can|"
    r"could|is|are|do|how|why|then|still|if)\b"
)
_ACTIVELY_GUARDING = (
    "Actively guarding means being in a guarding position within arm's length "
    "of an offensive player, not just standing nearby."
)


def _rule_topic(q: str) -> _Rule | None:
    if _LANE_RULE.search(q) or (
        _LANE_AREA.search(q)
        and _LANE_STAY.search(q)
        and re.search(r"\b(?:defenders?|defending|defense)\b", q)
        and (_LEGAL.search(q) or re.search(r"\b(?:how long|why can t|can (?:a|the) defender)\b", q))
    ):
        return "lane"
    if _SHOT_CLOCK.search(q) and (_CLOCK_MECHANICS.search(q) or _CLOCK_RESET.search(q)):
        return "clock"
    if _FG_TERM.search(q) and (
        _READ_NOTATION.search(q) or (_FG_THREES.search(q) and _FOLLOWUP.search(q))
    ):
        return "field_goals"
    if _SCREEN.search(q) and (_LEGAL.search(q) or _SCREEN_EDGE.search(q) or "moving screen" in q):
        return "screen"
    if _CHARGE.search(q) and (
        _CHARGE_COMPARE.search(q) or re.search(r"\b(?:what|how|why|is|does)\b", q)
    ):
        return "charge"
    if (
        _BONUS.search(q)
        and not re.search(r"\b(?:salary|contract|incentives?)\b", q)
        and re.search(
            r"\b(?:mean|works?|free throws?|who shoots|what (?:is|s|happens)|how many|"
            r"(?:how|when) (?:does|do) .{0,28}(?:get|enter|reach))\b",
            q,
        )
    ):
        return "fouls"
    if _FREE_THROWS.search(q) and (
        (_CONTACT.search(q) and _FOLLOWUP.search(q))
        or (
            re.search(r"\bfoul\w*\b", q)
            and re.search(r"\b(?:why do|why don t|which|what (?:kind|type)|when do)\b", q)
        )
    ):
        return "fouls"
    return None


def _previous_rule(history: tuple[Exchange, ...]) -> _Rule | None:
    for exchange in reversed(history[-3:]):
        if exchange.reply.status != "complete":
            break
        prior = normalize_text(exchange.message)
        if _ARCHIVE.search(prior) or _LEAGUE.search(prior):
            break
        if topic := _rule_topic(prior):
            return topic
        if not _FOLLOWUP.search(prior):
            break
    return None


def rule_answer(question: str, history: tuple[Exchange, ...]) -> str | None:
    if compares_total_to_average(question, history):
        return (
            "A per-game average divides the total by games played. Someone who plays "
            "more games can finish with a higher total despite a lower average."
        )
    q = normalize_text(question)
    if _ARCHIVE.search(q) or _LEAGUE.search(q):
        return None
    explicit = _rule_topic(q)
    topic = explicit or (_previous_rule(history) if _FOLLOWUP.search(q) else None)
    if topic == "lane":
        return _lane_rule(q, explicit=explicit is not None)
    if topic == "screen":
        return _screen_rule(q, explicit=explicit is not None)
    if topic == "charge":
        return _charge_rule(q, explicit=explicit is not None)
    if topic == "clock":
        return _clock_rule(q, explicit=explicit is not None)
    if topic == "fouls":
        return _foul_rule(q, explicit=explicit is not None)
    if topic == "field_goals":
        return _field_goal_rule(question, q, explicit=explicit is not None)
    return None


def _lane_rule(q: str, *, explicit: bool) -> str | None:
    # NBA Rule 10, Section VII: https://official.nba.com/rule-no-10-violations-and-penalties/
    if re.search(r"\boutside (?:the )?(?:paint|lane|key)\b", q):
        return "Defensive three seconds doesn't apply once the defender is fully outside the lane."
    if re.search(r"\b(?:passes|gives up) the ball\b", q) and (explicit or "guard" in q):
        return (
            "Once the player with the ball passes, that exception ends. The defender must "
            "leave the lane or actively guard an opponent. " + _ACTIVELY_GUARDING
        )
    if "actively guarding" in q or "arm s length" in q:
        if re.search(r"\b(?:does|must) .{1,30}(?:leave|step out)\b", q) and not re.search(
            r"\b(?:not|isn t|aren t|without)\b", q
        ):
            return (
                "No, a defender doesn't have to leave while actively guarding someone. "
                + _ACTIVELY_GUARDING
            )
        return (
            _ACTIVELY_GUARDING
            + " If a defender isn't doing that and isn't guarding the player with the ball, "
            "they can't stay in the lane beyond three seconds."
        )
    if re.search(r"\b(?:ball handler|player with the ball|has the ball)\b", q):
        return (
            "A defender guarding the player with the ball can stay in the lane without "
            "being within arm's length. If another defender comes up to actively guard "
            "the ball or the ball handler passes, the first defender has to actively "
            "guard someone or leave the lane."
        )
    if not explicit:
        return None
    return (
        "Once the offense controls the ball on the end where it's trying to score, "
        "a defender can't stay in the lane for more than three seconds unless they're "
        "guarding someone. " + _ACTIVELY_GUARDING + " The defender guarding the player "
        "with the ball doesn't have to stay that close."
    )


def _screen_rule(q: str, *, explicit: bool) -> str | None:
    # NBA Rules 10 XIV and 12B III: https://official.nba.com/rule-no-12-fouls-and-penalties/
    if _SCREEN_EDGE.search(q):
        if re.search(r"\b(?:screener|screen) (?:stays?|is|was|remains?) inbounds?\b", q):
            return (
                "A defender taking a route out of bounds doesn't make an inbounds screen "
                "illegal. The screener still has to give a moving defender room to avoid contact."
            )
        if re.search(r"\b(?:screener|screen|set)\b", q):
            return (
                "An offensive player can't step outside the frontcourt endline, the baseline "
                "behind the basket they're attacking, to set a screen. An inbounds screen "
                "before the pass is fine if it meets the usual screening rules."
            )
    moving = re.search(r"\b(?:move\w*|shuffl\w*|sideways|same direction|contact)\b", q)
    if not (explicit or (_SCREEN.search(q) and moving) or (moving and _LEGAL.search(q))):
        return None
    return (
        "A screen is when a teammate gets in a defender's way to give another player room. "
        "Give a moving defender enough time and space to avoid contact. A screener can move "
        "in the same direction and path as the defender, but can't slide sideways or move "
        "toward the defender to make contact."
    )


def _charge_rule(q: str, *, explicit: bool) -> str | None:
    # https://official.nba.com/comments-on-the-rules/#blockcharge
    if not _CHARGE_COMPARE.search(q) and re.search(
        r"\b(?:stand still|mov\w*|slid\w*|feet|planted)\b", q
    ):
        return (
            "No, the defender doesn't have to stand still. Once they've established legal "
            "guarding position, they can slide sideways or move backward to stay in front. "
            "They can't move toward the attacker to cause contact or step into their path "
            "after the attacker starts going up to shoot or pass."
        )
    if _CHARGE_COMPARE.search(q) or re.search(r"\b(?:spot|tell|difference|block|replay)\b", q):
        return (
            "Watch the defender before contact. Were they in legal position in time, "
            "or did they slide into the driver's path late? A defender can move sideways "
            "or back after getting set. The arc under the basket matters for help defenders, "
            "and close calls can be hard to judge without a replay."
        )
    if explicit or re.search(r"\b(?:turnover|possession|lose the ball|loses the ball)\b", q):
        return (
            "A charge is an offensive foul. The Knicks lose the possession and the other "
            "team takes the ball instead of the Knicks getting a chance to score."
        )
    return None


def _clock_rule(q: str, *, explicit: bool) -> str | None:
    # NBA Rule 7, Sections I, II and IV: https://official.nba.com/rule-no-7-24-second-clock/
    if re.search(
        r"\b(?:air ?ball\w*|(?:miss\w*|never (?:hits?|touch(?:es)?)|"
        r"(?:doesn t|didn t) (?:hit|touch)) (?:the )?rim|"
        r"(?:only|just) (?:hits?|hit|touch(?:es)?) (?:the )?backboard|"
        r"(?:hits?|hit) (?:only|just) (?:the )?backboard|backboard only)\b",
        q,
    ):
        return (
            "No reset if the ball misses the rim and the shooting team gets it back. "
            "It has only whatever time was left on the shot clock to try again."
        )
    if _CLOCK_REBOUND.search(q) and (
        explicit or _CLOCK_RESET.search(q) or re.search(r"\b(?:rim|backboard)\b", q)
    ):
        return (
            "If the shooting team gets its own miss back after it hits the rim, the NBA "
            "shot clock resets to 14 seconds, not 24. If the ball misses the rim and "
            "the same team gets it back, there's no reset."
        )
    if explicit and re.search(r"\b(?:violation\w*|expires?)\b", q):
        return (
            "The ball has to leave the shooter's hand before the shot clock expires, "
            "then hit the rim or go in. If the offense doesn't get a valid shot off in "
            "time, the other team gets the ball."
        )
    if _CLOCK_RESET.search(q):
        return (
            "When the other team takes possession, it normally gets 24 seconds. When "
            "the shooting team gets its own miss back after it hits the rim, it gets "
            "14 seconds. Getting back a miss that never touched the rim doesn't reset it."
        )
    if explicit:
        return (
            "The shot clock tells the offense when it has to shoot. It normally starts "
            "at 24 seconds when a team takes possession from the other team. "
            "The game clock tells you how much time is left in the period."
        )
    return None


def _foul_rule(q: str, *, explicit: bool) -> str | None:
    # NBA Rule 12B, Sections I and V: https://official.nba.com/rule-no-12-fouls-and-penalties/
    if _CONTACT.search(q) and (
        _FREE_THROWS.search(q) or re.search(r"\b(?:bump|contact|foul|whistle)\w*\b", q)
    ):
        return (
            "Yes, if the bump is called a defensive foul and the team getting fouled "
            "is in the bonus. It doesn't matter that the player was away from the ball. "
            "A bump without a foul call earns nothing. On an ordinary defensive foul before "
            "the bonus, the offense usually just inbounds the ball."
        )
    if _BONUS.search(q):
        if re.search(r"\b(?:how many|team foul limits?)\b", q):
            return (
                "In a regular quarter, the fifth qualifying team foul normally puts "
                "the opponent at the line. In overtime that's the fourth. In the last "
                "two minutes, a team that hasn't reached its limit gets only one more "
                "qualifying foul without giving up bonus free throws."
            )
        return (
            "The team in the bonus shoots free throws when its opponent commits another "
            "qualifying defensive foul, even if nobody was shooting. It's the team "
            "getting fouled that shoots, not the team that ran up the fouls."
        )
    if explicit:
        return (
            "A defensive foul on someone already shooting usually gives them free throws. "
            "On an ordinary foul before a shot, the offense usually just inbounds the ball "
            "unless it's in the bonus because the other team has committed enough team fouls."
        )
    return None


def _field_goal_rule(question: str, q: str, *, explicit: bool) -> str | None:
    if _FG_THREES.search(q):
        return (
            "Made threes are included in total field goals made. They also appear in the "
            "three-point line, which is just the subset of shots from behind the arc. "
            "Don't add the two makes columns together."
        )
    if not explicit:
        return None
    if re.search(r"\bfg\s*%|\bfield goal percentage\b", question, re.I):
        return (
            "Field goal percentage is the share of a player's field goal attempts they "
            "made. Twos and threes both count. Free throws don't."
        )
    if match := _FG_EXAMPLE.search(question):
        made, attempts = match.groups()
        return (
            f"FG means field goals. In this example the player made {made} shots on "
            f"{attempts} attempts. That includes shots worth two or three points, "
            "but not free throws."
        )
    if re.search(r"\b(?:fgm|fga)\b", q):
        return "FGM means field goals made. FGA means field goals attempted."
    return (
        "FG means field goals. The first number is shots made and the second is shots "
        "attempted. That includes both twos and threes, but not free throws."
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


_LINEUP_DECISION = re.compile(
    r"\b(?:should|could|would|can|want|prefer|keep|stick with|rather|do we|do you|"
    r"who (?:closes|starts|finishes)|any reason)\b"
)
_CLOSING_UNIT = re.compile(
    r"\b(?:clos(?:e|es|ing) (?:with|together|the game)|clos(?:e|es|ing) (?:lineup|unit|five)|"
    r"(?:finish|play|start) together|(?:start|finish|clos(?:e|es|ing)) games?|"
    r"want .{1,45} closing|closing against|who (?:closes|starts|finishes))\b"
)
_POSITION_CHOICE = re.compile(
    r"\bat (?:center|the point|(?:point |shooting )?guard|(?:small |power )?forward)\b"
)


def lineup_choice(q: str) -> bool:
    return bool(
        (" or " in q and _POSITION_CHOICE.search(q))
        or (_LINEUP_DECISION.search(q) and _CLOSING_UNIT.search(q))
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
        or (lineup_choice(q) and re.search(r"\b(?:or|and|together|against|if|with both)\b", q))
        or _SEQUENCE.search(q)
        or (not fixed and q.count(" and ") > 1)
    ):
        return None
    aliases = roster_aliases(names)
    for alias, name in aliases.items():
        question = re.sub(rf"\b{alias}\b", name, question, flags=re.I)
        prior = re.sub(rf"\b{alias}\b", name, prior, flags=re.I)
    parts = tuple(filter(None, (s.strip() for s in re.split(r"[?!.;]+\s*", question))))
    if not parts:
        return None
    choice = normalize_text(question if " or " in q else prior if "still" in q else "")
    left, _, right = choice.partition(" or ")
    alternatives = tuple(
        name
        for name in names
        if f" {normalize_text(name)} " in f" {left} " or f" {normalize_text(name)} " in f" {right} "
    )
    if len(alternatives) != 2 or not all(
        any(f" {normalize_text(name)} " in f" {part} " for name in alternatives)
        for part in (left, right)
    ):
        alternatives = ()
    return Scenario(
        fixed,
        parts[:-1],
        parts[-1],
        previous.roles if previous else {},
        alternatives,
    )
