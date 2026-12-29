"""Choose one answer path from bounded fan history and the last committed evidence."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from app.conversation import named_play, persona, tactics, team_talk
from app.conversation.basketball import fan_request, quiz_turn, quiz_verdict
from app.conversation.clutch_sheet import clutch_sheet
from app.conversation.cohort_windows import team_trend
from app.conversation.compose import Stop
from app.conversation.domain import Exchange
from app.conversation.facts import FactDesk
from app.conversation.gate import team_ids_in_text
from app.conversation.inquiry import (
    Interpreter,
    calculation,
    interpret_comparison,
    pending_comparison,
    unresolved,
)
from app.conversation.insights import explains_comparison, wants_facts
from app.conversation.play_state import Play
from app.conversation.publication import Publication
from app.conversation.scenario import rule_answer
from app.conversation.season_brief import JUDGMENT_NOTE, brief_facts, judgment
from app.conversation.season_facts import PlayerSeason
from app.conversation.season_request import asks_season, measure_request
from app.conversation.season_sheet import latest_sheet
from app.conversation.stat_sheet import Sheet
from app.conversation.store import Attempt
from app.services.query_operation_decisions import UNSUPPORTED_LIVE
from app.services.query_operations import normalize_text, tracking_limit

Topic = Literal["clutch", "team", "play", "stat", "lesson", "open"]
LONG = 12

_PLAY = re.compile(
    r"\b(?:"
    r"pick[- ]and[- ](?:roll|pop)|screen\w*|switch\w*|zone|coverage|hedge|blitz|closeouts?|"
    r"draw(?:ing)? up|set play|a play|their play|inbound\w*|timeout|help side|weak side|"
    r"double team|matchup|game plan|possession|crash\w*|paint|elbow|corner|cutters?|"
    r"space the floor|fast break|foul(?:s|ed)? if|in the bonus|second[- ]chance|"
    r"(?<!best )defenders?|open it up|change our (?:offense|defense)|"
    r"guard(?:ing)? (?:the|their|him|them|a|your)|help(?:s|ing)? on|helping inside|"
    r"stays? (?:attached|home)|close with|(?:has|off|handles?) the ball|ball handler|"
    r"need a (?:stop|bucket)|finish together|at center|an assist if|good shot (?:off|after)|"
    r"their (?:hot )?(?:big|wing|guard|lead guard|point guard)|would you use|quiz|"
    r"what (?:is|are|does) an?|"
    r"(?:how|who) (?:do|does|should|would|can|could) (?:we|you|i|they|he|the knicks) "
    r"(?:guard|defend|attack|stop|beat|run|use|cover))\b",
    re.I,
)
_STAT_ASK = re.compile(
    r"\b(?:"
    r"how many|averag\w*|per[- ]game|ppg|box score|(?:final )?score of|final score|total|"
    r"stats (?:for|from)|interesting stat|percentages?|regular[- ]season|shot mix|slices|"
    r"what(?:'s| is| was) .{0,20}record|record (?:against|at|on|in|vs)|appearances|drought|"
    r"(?:first|second|third|fourth) quarter|points allowed|led|leader|leads (?:the|us|our|in)|"
    r"as of|through|thru|last night|yesterday|tomorrow|(?:last|next|that) game|play next|"
    r"closest (?:\w+ ){0,3}game|(?:highest|lowest)[- ]scoring|from the line|numbers behind|"
    r"biggest (?:loss|win|run|lead|comeback)|in games|playoff games|different player|lately|"
    r"since the (?:championship|title)|(?:scoring|averaging) (?:more|less|better|worse)|"
    r"what season|latest|results|compared with|compare this season|recent form|scored \d+|"
    r"compare .{0,60}\b(?:points|assists|rebounds|threes|scorers|wins|losses)|"
    r"when (?:do|did|is|was) (?:the|we|they|he)|who won|"
    r"did \w+(?: \w+)? (?:score|play|win|have|do|beat|lose|shoot|make|grab))\b|\b20\d\d\b",
    re.I,
)
_TEAM = re.compile(
    r"\b(?:we|we're|our|us|knicks|team|roster|bench|starters?|starting (?:five|lineup)|rotation|"
    r"offense|defense|season|this year|the year|last year|minutes|garden|front office|"
    r"crunch time|close games|last shot)\b",
    re.I,
)


_LEANS_ON_LAST = re.compile(
    r"\b(?:he|his|him|he's|that|those)\b|^(?:compare|what about|how about|and|now)\b", re.I
)


_CLUTCH = re.compile(
    r"\b(?:clutch|crunch time|closers?|chok(?:e|es|ed|ing|ers?)|collaps(?:e|es|ed|ing)|"
    r"clos(?:e|ing) (?:(?:out|these|those|the|our|any) )*games?|close ones|"
    r"clos(?:e|ing) (?:\w+ )?(?:it |them )?out|finish(?:ing)? (?:out )?(?:games|them off)|"
    r"tight (?:games?|ones)|nail ?-?biters?|(?:one|two)[- ]possession games?|"
    r"(?:last|final|winning|big) shots?|game[- ]winners?|final (?:minutes?|seconds)|"
    r"down the stretch|(?:last|final) (?:few|two|three|five|\d) minutes|"
    r"(?:it's|games? (?:is|are|gets?)|when) close|fold(?:s|ed|ing)?|under pressure|"
    r"closing(?! (?:out )?(?:on|in|the gap))|finish(?:ing)? (?:\w+ )?off|"
    r"(?<!too )(?<!of )late(?! (?:season|last|this|november|december|january|round|bloomer))|"
    r"end of (?:the |close )?games?|game on the line|overtime|"
    r"(?:blow|blows|blew|blown|blowing|hold|holding|protect|protecting|lose|losing|give up|"
    r"giving up) (?:\w+ ){0,2}leads?|"
    r"(?:fall|falls|falling|fell) apart|in the (?:fourth|4th)|(?:fourth|4th) quarters?)\b",
    re.I,
)
_ONE_GAME = re.compile(
    r"\b(?:last night|yesterday|tonight|tomorrow|(?:last|next|that|this) game|closest game|\d{4}|"
    r"(?:jan|feb|mar|apr|oct|nov|dec)\w* \d+|"
    r"foul (?:or|up)|up (?:three|two|3|2)|worst|play-by-play|knicks'|score of|season series|"
    r"playoffs?|finals)\b",
    re.I,
)
_MOVED_ON = re.compile(
    r"\b(?:trad(?:e|es|ed|ing)|contend\w*|title|championship|bench|minutes|starters?|"
    r"starting|rotation|rebound\w*|overall|draft|sign|roster)\b",
    re.I,
)


_SEASON_STAT = re.compile(
    r"\b(?:points|assists|steals|blocks|averag\w*|per[- ]game|ppg|season|total|record|quarter)\b",
    re.I,
)
# Enough on its own to leave a play or a stat behind.
_VERDICT = re.compile(
    r"\b(?:contend\w*|washed|overrated|underrated|trad(?:e|es|ed|ing)|playoff team|any good|"
    r"better than|worse than|worth|best player|worst player|legit|cooked|for real|"
    r"(?:this|last) (?:year|season)|faith|hope|title|(?:fell|fallen|falling) off|struggl\w*|"
    r"slump\w*|declin\w*)\b",
    re.I,
)
_SAME_FOR = re.compile(r"^(?:what about|how about|and)\b", re.I)


def _transition(now: Topic | None, message: str, sheet: Sheet | None) -> Topic | None:
    """None means the answer depends on history or the roster we haven't loaded yet."""
    if persona.definition(message):
        return "lesson"
    if _PLAY.search(message) or named_play.SET_REQUEST.fullmatch(normalize_text(message)):
        return "play"
    opponent = team_ids_in_text(message) - {"NYK"}
    one_game = opponent or _ONE_GAME.search(message)
    if not one_game and _CLUTCH.search(message):
        return "clutch"
    words = len(message.split())
    stat = _STAT_ASK.search(message)
    if now in (None, "clutch") and not (
        one_game
        or words > LONG
        or _MOVED_ON.search(message)
        or (stat and _SEASON_STAT.search(message))
    ):
        return now
    if stat:
        return "stat"
    if opponent:
        return "open"
    if not sheet or not now:
        return None
    if now == "stat" and words <= 4 and _SAME_FOR.search(message):
        return now
    verdict = _VERDICT.search(message)
    knick = sheet.named(message)
    if not verdict and (
        now == "play"
        or (now in {"stat", "lesson"} and _LEANS_ON_LAST.search(message) and not knick)
    ):
        return now
    if _TEAM.search(message) or knick or verdict:
        return "team"
    if words > LONG:
        return "open"
    return "team" if now == "clutch" else now


async def _subject(
    desk: FactDesk, message: str, history: tuple[Exchange, ...], has_play: bool
) -> tuple[Topic, Sheet | None]:
    message = message.replace("\u2019", "'")
    subject = _transition(None if history else "open", message, None)
    if subject in ("play", "stat", "lesson"):
        return subject, None
    sheet = await latest_sheet(desk)
    if not sheet:
        return "open", None
    if subject:
        return subject, sheet

    # An interrupted question still changes the subject. Its reply isn't evidence.
    now: Topic | None = "open"
    for past in history:
        text = past.message.replace("\u2019", "'")
        now = "lesson" if rule_answer(text, ()) else _transition(now, text, sheet)
    # A completed example (e.g. a rebound) can be the basis for the next decision.
    # A new definition has already returned above, without inheriting any assignments.
    if now == "lesson" and has_play:
        now = "play"
    now = _transition(now, message, sheet)
    assert now is not None
    if (
        now == "open"
        and len(message.split()) <= LONG
        and not team_ids_in_text(message) - {"NYK"}
        and any(
            past.reply.status == "complete" and sheet.named(past.reply.text)
            for past in history[-3:]
        )
    ):
        now = "team"
    return now, sheet


@dataclass
class Plan:
    route: Literal["draft", "play", "clarification", "discussion", "conversation"]
    messages: list[dict[str, Any]]
    roster: tuple[PlayerSeason, ...] = ()
    previous: Play | None = None
    checked: str = ""
    basis: str = ""


async def _bind_subject(desk: FactDesk, question: str, decision: str) -> str | None:
    """In a compound request a local antecedent outranks a previous turn's subject."""
    pronoun = re.compile(r"\b(?:he|his|him)\b", re.I)
    if not pronoun.search(question):
        return question
    sheet = await latest_sheet(desk)
    if not sheet or sheet.named(question):
        return question
    subjects = sheet.named(decision)
    if not subjects:
        return question
    if len(subjects) != 1:
        return None
    return pronoun.sub(lambda m: subjects[0] + ("'s" if m[0].lower() == "his" else ""), question)


async def plan(
    attempt: Attempt,
    desk: FactDesk,
    publication: Publication,
    budget: int,
    checking: Callable[[], None],
    interpret: Interpreter,
) -> str | Plan:
    """Return a checked reply directly, or all inputs for exactly one generation path."""
    message, history, state = attempt.message, attempt.history, attempt.facts_state
    normalized = normalize_text(message)
    if limit := tracking_limit(normalized):
        await desk.season_context(message)
        return limit
    if limit := (
        persona.missing_context(message, history)
        or tactics.historical_scheme(message)
        or rule_answer(message, history)
    ):
        return limit

    if quiz := quiz_turn(history, message):
        checking()
        result = await desk.lookup(quiz[0])
        if not desk.leader or len(desk.answer_refs) != 1:
            if result["status"] == "unavailable":
                raise Stop("unavailable")
            return "I couldn't verify a single leader for that quiz question."
        if not quiz[1]:
            return quiz[0]
        fact = desk.facts[desk.answer_refs[0]]
        verdict = quiz_verdict(message, fact.subject, desk.lexicon)
        return f"{verdict} {publication.checked([fact])}"

    request = fan_request(message)
    question = request.question if request.premise else team_trend(request.question)
    if request.decision:
        resolved = await _bind_subject(desk, question, request.decision)
        if resolved is None:
            return "Which player should I check?"
        question = resolved
    last = history[-1] if history and history[-1].reply.status == "complete" else None
    previous = state.get("play") if last else None
    intent = None if request.premise else calculation(question, state)
    live_clutch = _CLUTCH.search(question) and not _ONE_GAME.search(question)
    if live_clutch and intent != "event":
        intent = None
    subject, sheet = (
        ("open", None)
        if request.premise or request.decision or intent
        else await _subject(desk, message, history, bool(previous))
    )
    if (
        last
        and not previous
        and not request.premise
        and not request.decision
        and not intent
        and subject in {"stat", "open"}
        and not (sheet and sheet.named(question))
        and pending_comparison(question, state)
        and persona.discussion_kind(question, history) in {None, "strategy"}
    ):
        checking()
        choice = await interpret_comparison(interpret, last, question)
        if choice == "clarify":
            return "Do you want the difference, the order, or a different comparison?"
        intent = choice
    if intent or request.decision:
        checking()
        outcome = await desk.lookup(question, request=intent)
        if desk.answer_refs:
            checked = publication.checked(desk.facts[ref] for ref in desk.answer_refs)
            if not request.decision:
                return checked
            messages = persona.discussion(
                history,
                message,
                f"The fan will already see this checked answer: {checked} "
                "Address the remaining judgment directly. Don't repeat the answer or numbers.",
                "interpret",
                tactical=False,
            )
            assert messages is not None
            return Plan("draft", messages, checked=checked)
        if outcome["status"] == "unavailable":
            raise Stop("unavailable")
        if not intent:
            return desk.clarification or outcome.get("message") or "Which stat should I check?"
        if intent == "event" and outcome["status"] in {"ambiguous", "not_found"}:
            return desk.clarification or outcome.get("message") or unresolved(intent)
        return desk.clarification or unresolved(intent)
    if subject == "lesson":
        previous = None
    # Preserve the subject without inheriting the last operation. Asking for a
    # judgment after a measurement is neither a second lookup nor a play request.
    discussion = persona.discussion_kind(question, history)
    if subject == "stat" and (
        discussion == "opinion"
        or (
            not measure_request(normalized, state)
            and re.search(
                r"\b(?:sell me on|convince me|(?:just|pretty|look|looks|seem|seems) average)\b",
                normalized,
            )
        )
    ):
        subject, sheet = "team", await latest_sheet(desk)
    brief = []
    if subject == "clutch" and sheet:
        sheet = await clutch_sheet(sheet)
        kind = "opinion"
    elif request.premise:
        kind = "opinion"
    else:
        if judgment(question, history):
            brief = await brief_facts(desk, question)
        kind = "opinion" if brief else discussion

    explicit_measure = not kind and measure_request(normalized, state)
    measure = explicit_measure or (not kind and subject != "team" and asks_season(question, state))
    factual = measure or (not kind and wants_facts(question, state))
    team = subject in ("team", "clutch")
    tactical = (
        not team
        and not measure
        and kind not in {"interpret", "opinion"}
        and tactics.tactical(message, bool(previous), factual)
    )
    found = None
    if (
        not brief
        and subject != "clutch"
        and (
            explains_comparison(message, state, history[-1].reply.id if history else "")
            or (kind == "interpret" and (state.get("sample") or state.get("short_average")))
            or (factual and not tactical and (not team or measure))
        )
    ):
        checking()
        found = await desk.lookup(question)
        if found["status"] == "unsupported" and found.get("message") == UNSUPPORTED_LIVE:
            return (
                f"I can check the Knicks' {desk.season} archive. "
                "I can't verify live updates or unpublished results."
            )

    if desk.answer_refs and explicit_measure:
        return publication.checked(desk.facts[ref] for ref in desk.answer_refs)
    if sheet and (
        team or (subject == "open" and not (tactical or found or brief) and kind != "lesson")
    ):
        if sheet.named(message):
            await desk.season_context(message)
        publication.sheet = sheet
        publication.subjects = team_talk.last_subjects(sheet, history, message)
        if history and history[-1].reply.status == "complete":
            if basis := sheet.role_basis(message, publication.subjects):
                return basis
        checked = found if found and found["status"] == "found" else None
        basis = "" if checked else team_talk.player_basis(sheet, publication.subjects, message)
        messages = team_talk.conversation(
            sheet, history, message, checked, publication.subjects, basis
        )
        return Plan("draft", messages, basis=basis)

    if found and found["status"] == "ambiguous":
        return desk.clarification or Plan(
            "clarification", persona.clarification_request(history, message, found)
        )
    if desk.answer_refs:
        return publication.checked(desk.facts[ref] for ref in desk.answer_refs)

    context = ""
    discussion = None
    roster: tuple[PlayerSeason, ...] = ()
    if not found:
        if tactical:
            kind = kind or "strategy"
        if kind or persona.talking_hoops(message) or state.get("scope"):
            context, roster = await desk.season_context(message)
        if tactical and (
            limit := named_play.missing_play_target(
                message, [p.full_name for p in roster], desk.season
            )
        ):
            return limit
        if request.premise:
            context += team_talk.PREMISE_NOTE
        discussion = persona.discussion(history, message, context, kind, tactical=tactical)
        if previous and kind == "interpret" and discussion:
            # Check the explanation as a whole before a retry can repeat a public prefix.
            return Plan("draft", discussion)
        if tactical and discussion:
            play = (
                Play.model_validate(previous)
                if previous
                and roster
                and desk.persisted_state(set()).get("release") == state.get("release")
                else None
            )
            return Plan("play", discussion, roster, play)

    messages = discussion or persona.conversation(history, message, budget)
    if context and not discussion:
        messages[0]["content"] += "\n" + context
    if brief:
        messages.insert(-1, persona.facts_note(brief, JUDGMENT_NOTE))
    elif found and found["status"] == "found":
        messages.insert(-1, persona.facts_note(found["facts"], found.get("message")))
    elif found:
        messages.insert(-1, persona.lookup_note(found))
    return Plan("discussion" if discussion else "conversation", messages)
