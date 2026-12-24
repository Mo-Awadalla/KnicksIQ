from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any

import httpx
from app.conversation import persona, tactics
from app.conversation.basketball import fan_request, quiz_turn, quiz_verdict
from app.conversation.facts import FactDesk
from app.conversation.gate import Violation
from app.conversation.insights import explains_comparison, wants_facts
from app.conversation.play_state import Play
from app.conversation.provider import (
    Completion,
    ProviderConfig,
    ProviderError,
    ToolCallDraft,
    request_body,
    stream_completion,
)
from app.conversation.publication import Publication
from app.conversation.scenario import rule_answer
from app.conversation.season_brief import JUDGMENT_NOTE, brief_facts, judgment
from app.conversation.season_request import asks_season
from app.conversation.store import Attempt, ConversationStore, Fenced, StoreUnavailable
from app.core.config import Settings
from app.core.logging import get_logger
from app.services.analyst_budget import BudgetReservation, BudgetStoreUnavailable
from app.services.query_operation_decisions import UNSUPPORTED_LIVE
from app.services.query_operations import normalize_text, tracking_limit

MAX_REPLY_CHARS = 4_000
MAX_REPAIRS = 2
OUTPUT_TOKENS_PER_CALL = 600
MAX_LOOKUPS_PER_ROUND = 3
FINALIZE_SECONDS = 5.0
GENERATION_MARGIN_SECONDS = 3.0

Emit = Callable[[str, dict[str, Any]], None]
logger = get_logger("knicksiq.conversation")


def _measure_request(question: str, state: dict[str, Any]) -> bool:
    if re.search(r"\b(?:should|would|could|opinion|take on|what if)\b", question):
        return False
    return bool(
        re.search(
            r"\b(?:per game leader|games played|points per game|minutes per game|"
            r"percentages?|records?|field goals?|free throws?|makes and attempts|"
            r"(?:who|which team) did .{1,35} (?:play|face)|"
            r"(?:shoot|shot|shooting|percentage|better) from (?:three|deep|the line|the field))\b",
            question,
        )
        or (
            state.get("measure_set")
            and re.search(
                r"\b(?:those|these|same|each|those numbers|both|totals?|"
                r"those averages|per game|in the playoffs|full season)\b",
                question,
            )
        )
    )


def lease_seconds(settings: Settings) -> float:
    return settings.analyst_deadline_seconds + FINALIZE_SECONDS


def provider_config(settings: Settings) -> ProviderConfig | None:
    if settings.ai_provider.lower() in {"mock", "none", "disabled"} or not settings.ai_api_key:
        return None
    allowed = settings.openrouter_allowed_models
    if allowed and settings.ai_chat_model not in allowed:
        return None
    return ProviderConfig(
        base_url=settings.ai_base_url,
        api_key=settings.ai_api_key,
        model=settings.ai_chat_model,
        reasoning_effort=settings.ai_reasoning_effort,
        max_tokens=OUTPUT_TOKENS_PER_CALL,
    )


class _Stop(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class Quality:
    calls: int = 0
    tool_rounds: int = 0
    prefetch: bool = False
    continuations: int = 0
    truncated: bool = False
    violations: list[str] = field(default_factory=list)


class Turn:
    def __init__(self, store: ConversationStore, attempt: Attempt, settings: Settings, emit: Emit):
        self.store, self.attempt, self.settings, self.emit = store, attempt, settings, emit
        self.desk = FactDesk(
            settings.dataset_season,
            attempt.facts_state,
            settings.analyst_evidence_tokens,
            attempt.request_id,
        )
        self.publication = Publication(
            self.desk.facts,
            self.desk.lexicon,
            [*(past.message for past in attempt.history), attempt.message],
        )
        self.text = ""
        self.quality = Quality()

    async def run(self) -> None:
        status, reason, fenced = "interrupted", "unavailable", False
        generation = max(1.0, self.settings.analyst_deadline_seconds - GENERATION_MARGIN_SECONDS)
        try:
            async with asyncio.timeout(generation):
                status, reason = await self._generate()
        except Fenced:
            fenced = True
        except _Stop as stop:
            reason = stop.reason
        except TimeoutError:
            reason = "deadline"
        except asyncio.CancelledError:
            reason = "disconnected"
            current = asyncio.current_task()
            if current is not None:
                current.uncancel()
        except (ProviderError, StoreUnavailable, BudgetStoreUnavailable):
            reason = "unavailable"
        except Exception as exc:
            logger.error("conversation.turn_failed", error_type=type(exc).__name__)
        await self._finalize(status, reason, fenced)

    async def _finalize(self, status: str, reason: str, fenced: bool) -> None:
        request_id = self.attempt.request_id
        try:
            async with asyncio.timeout(FINALIZE_SECONDS):
                await self.desk.close()
                if fenced:
                    raise Fenced()
                snapshot = await self.store.settle(
                    self.attempt,
                    status,
                    reason if status == "interrupted" else "",
                    self.text,
                    self.desk.persisted_state(self.publication.shown)
                    if status == "complete"
                    else None,
                )
            self.emit("settled", {"request_id": request_id, "snapshot": snapshot.public()})
            outcome = status
        except Fenced:
            self.emit("recovery", {"request_id": request_id, "code": "fenced", "retryable": False})
            outcome = "fenced"
        except Exception:
            self.emit(
                "recovery",
                {"request_id": request_id, "code": "outcome_unknown", "retryable": False},
            )
            outcome = "outcome_unknown"
        q = self.quality
        logger.info(
            "conversation.turn",
            command_id=request_id,
            outcome=outcome,
            reason=reason if status == "interrupted" else None,
            calls=q.calls,
            tool_rounds=q.tool_rounds,
            lookups=self.desk.lookups,
            prefetch=q.prefetch,
            violations=q.violations,
            continuations=q.continuations,
            truncated=q.truncated,
            reply_chars=len(self.text),
        )

    async def _publish(self, sentence: str) -> None:
        if self.quality.continuations and sentence.strip() and sentence.strip() in self.text:
            return
        chunk = sentence if self.text else sentence.lstrip()
        if self.text and not self.text[-1].isspace() and not chunk[:1].isspace():
            chunk = " " + chunk
        if len(self.text) + len(chunk) > MAX_REPLY_CHARS:
            self.quality.truncated = True
            raise _Stop("incomplete")
        await self.store.checkpoint(self.attempt, self.text + chunk)
        self.text += chunk
        self.emit("delta", {"request_id": self.attempt.request_id, "text": chunk})

    async def _generate(self) -> tuple[str, str]:
        settings = self.settings
        config = provider_config(settings)
        if config is None:
            return "interrupted", "unavailable"
        message = self.attempt.message
        found = None
        discussion = None
        normalized = normalize_text(message)
        if limit := tracking_limit(normalized):
            await self.desk.season_context(message)
            await self._publish(limit)
            return "complete", ""
        if limit := (
            persona.missing_context(message, self.attempt.history)
            or tactics.historical_scheme(message)
            or rule_answer(message, self.attempt.history)
        ):
            await self._publish(limit)
            return "complete", ""
        quiz = quiz_turn(self.attempt.history, message)
        prior = self.attempt.history[-1].reply.id if self.attempt.history else ""
        request = fan_request(message)
        brief = (
            await brief_facts(self.desk, request.question)
            if not quiz and not request.premise and judgment(request.question, self.attempt.history)
            else []
        )
        kind = (
            "opinion"
            if request.premise or brief
            else persona.discussion_kind(request.question, self.attempt.history)
        )
        state = self.attempt.facts_state
        names: list[str] = []
        previous = (
            state.get("play")
            if self.attempt.history and (self.attempt.history[-1].reply.status == "complete")
            else None
        )
        measure = (
            not kind
            and not brief
            and (_measure_request(normalized, state) or asks_season(request.question, state))
        )
        factual = measure or (not kind and wants_facts(request.question, state))
        tactical = (
            not measure
            and kind not in {"interpret", "opinion"}
            and tactics.tactical(message, bool(previous), factual)
        )
        if not brief and (
            quiz
            or explains_comparison(message, state, prior)
            or (kind == "interpret" and (state.get("sample") or state.get("short_average")))
            or (factual and not tactical)
        ):
            self.quality.prefetch = True
            self.emit("checking", {"request_id": self.attempt.request_id})
            found = await self.desk.lookup(quiz[0] if quiz else request.question)
            if found["status"] == "unsupported" and found.get("message") == UNSUPPORTED_LIVE:
                await self._publish(
                    f"I can check the Knicks' {self.desk.season} archive. "
                    "I can't verify live updates or unpublished results."
                )
                return "complete", ""
        refs = self.desk.answer_refs
        clarification = found if found and found["status"] == "ambiguous" and not quiz else None
        if clarification:
            if self.desk.clarification:
                await self._publish(self.desk.clarification)
                return "complete", ""
            messages = persona.clarification_request(self.attempt.history, message, clarification)
        elif quiz:
            if not self.desk.leader or len(refs) != 1:
                if not found or found["status"] == "unavailable":
                    return "interrupted", "unavailable"
                await self._publish("I couldn't verify a single leader for that quiz question.")
            elif not quiz[1]:
                await self._publish(quiz[0])
            else:
                fact = self.desk.facts[refs[0]]
                verdict = quiz_verdict(message, fact.subject, self.desk.lexicon)
                await self._publish(f"{verdict} {self.publication.checked([fact])}")
            return "complete", ""
        elif refs:
            await self._publish(self.publication.checked(self.desk.facts[ref] for ref in refs))
            return "complete", ""
        else:
            context = ""
            if not found:
                if tactical:
                    kind = kind or "strategy"
                if kind or persona.talking_hoops(message) or state.get("scope"):
                    context, names = await self.desk.season_context(message)
                if request.premise:
                    context += (
                        " The fan supplied a premise, not a request to retrieve it. Treat it as "
                        "conditional, not verified. Don't repeat figures or assert events. "
                        "Give your decision on the question that follows it and explain the "
                        "tradeoff on the court. Don't ask for a game date."
                    )
                discussion = persona.discussion(
                    self.attempt.history, message, context, kind, tactical=tactical
                )
            messages = discussion or persona.conversation(
                self.attempt.history, message, settings.analyst_input_tokens
            )
            if context and not discussion:
                messages[0]["content"] += "\n" + context
            if brief:
                messages.insert(-1, persona.facts_note(brief, JUDGMENT_NOTE))
            elif found and found["status"] == "found":
                messages.insert(-1, persona.facts_note(found["facts"], found.get("message")))
            elif found:
                messages.insert(-1, persona.lookup_note(found))
        timeout = httpx.Timeout(settings.ai_request_timeout_seconds, connect=5.0)
        async with httpx.AsyncClient(
            timeout=timeout, trust_env=False, follow_redirects=False
        ) as client:
            if tactical and discussion:
                topic = self.desk.persisted_state(set())
                previous_play = (
                    Play.model_validate(previous)
                    if previous and topic.get("release") == state.get("release") and names
                    else None
                )

                async def private(messages: list[dict[str, Any]]) -> str:
                    if self.quality.calls >= settings.analyst_max_model_calls:
                        raise _Stop("incomplete")
                    result, raw, _ = await self._call(client, config, messages, False, private=True)
                    if result.finish != "stop" or result.tool_calls:
                        raise _Stop("incomplete")
                    return raw

                checked = await tactics.investigate(
                    private, discussion, self.attempt.history, message, names, previous_play
                )
                if not checked:
                    return "interrupted", "incomplete"
                play, answer = checked
                topic["play"] = play.model_dump(exclude_none=True)
                await self._publish(answer)
                return "complete", ""
            while True:
                if self.quality.calls >= settings.analyst_max_model_calls:
                    return "interrupted", "incomplete"
                offer_tools = (
                    not clarification
                    and not discussion
                    and self.quality.tool_rounds < settings.analyst_max_tool_rounds
                )
                completion, said, violation = await self._call(
                    client, config, messages, offer_tools
                )
                if violation is not None:
                    self.quality.violations.append(violation.reason)
                    if self.quality.continuations >= MAX_REPAIRS:
                        return "interrupted", "incomplete"
                    self.quality.continuations += 1
                    if self.text:
                        messages.append({"role": "assistant", "content": self.text})
                    messages.append(
                        persona.continuation_note(violation, has_facts=bool(self.desk.facts))
                    )
                    continue
                if completion.tool_calls:
                    if clarification:
                        return "interrupted", "incomplete"
                    self.quality.tool_rounds += 1
                    self.emit("checking", {"request_id": self.attempt.request_id})
                    messages.append(self._assistant_tools(said, completion.tool_calls))
                    messages.extend(await self._answer(completion.tool_calls))
                    continue
                if completion.finish == "stop":
                    if not self.text or any(
                        self.desk.facts[ref].authority not in self.publication.shown for ref in refs
                    ):
                        return "interrupted", "incomplete"
                    return "complete", ""
                self.quality.truncated = True
                return "interrupted", "incomplete"

    async def _call(
        self,
        client: httpx.AsyncClient,
        config: ProviderConfig,
        messages: list[dict[str, Any]],
        offer_tools: bool,
        *,
        private: bool = False,
    ) -> tuple[Completion, str, Violation | None]:
        reservation = await BudgetReservation.reserve(self.settings.analyst_call_reservation_usd)
        if reservation is None:
            raise _Stop("budget")
        self.quality.calls += 1
        completion = Completion()
        said = ""
        violation: Violation | None = None
        body = request_body(config, messages, [persona.LOOKUP_TOOL] if offer_tools else None)
        try:
            async with aclosing(stream_completion(client, config, body, completion)) as stream:
                async for text in stream:
                    said += text
                    if private:
                        if len(said) > MAX_REPLY_CHARS:
                            raise _Stop("incomplete")
                        continue
                    for compiled in self.publication.feed(text):
                        if isinstance(compiled, Violation):
                            violation = compiled
                            break
                        await self._publish(compiled)
                    if violation is not None:
                        break
            if not private and violation is None and completion.finish in {"stop", "tool_calls"}:
                for compiled in self.publication.end():
                    if isinstance(compiled, Violation):
                        violation = compiled
                        break
                    await self._publish(compiled)
        finally:
            await reservation.settle(completion.cost)
        return completion, said, violation

    @staticmethod
    def _assistant_tools(said: str, calls: list[ToolCallDraft]) -> dict[str, Any]:
        return {
            "role": "assistant",
            "content": said or None,
            "tool_calls": [
                {
                    "id": call.id or f"call_{call.index}",
                    "type": "function",
                    "function": {"name": call.name or "unknown", "arguments": call.arguments},
                }
                for call in calls
            ],
        }

    async def _answer(self, calls: list[ToolCallDraft]) -> list[dict[str, Any]]:
        results = []
        for position, call in enumerate(calls):
            content = await self._tool_result(call, position)
            results.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id or f"call_{call.index}",
                    "content": json.dumps(content, ensure_ascii=False),
                }
            )
        return results

    async def _tool_result(self, call: ToolCallDraft, position: int) -> dict[str, Any]:
        if self.quality.tool_rounds > self.settings.analyst_max_tool_rounds:
            return {"status": "error", "error": "lookup limit reached for this reply"}
        if call.name != "lookup":
            return {"status": "error", "error": "unsupported tool"}
        try:
            arguments = json.loads(call.arguments)
        except ValueError:
            arguments = None
        question = arguments.get("question") if isinstance(arguments, dict) else None
        if not isinstance(question, str) or not question.strip():
            return {"status": "error", "error": "invalid arguments: a question is required"}
        if position >= MAX_LOOKUPS_PER_ROUND:
            return {"status": "error", "error": "too many lookups at once; ask one question"}
        return await self.desk.lookup(question)
