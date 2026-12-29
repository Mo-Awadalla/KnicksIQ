from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from contextlib import aclosing
from time import monotonic
from typing import Any

import httpx
from app.conversation import persona, tactics, topics
from app.conversation.compose import Quality, Stop, compose
from app.conversation.facts import FactDesk
from app.conversation.gate import Violation
from app.conversation.inquiry import calculation
from app.conversation.provider import (
    STREAM_CONTINUATIONS,
    Completion,
    ProviderConfig,
    ProviderError,
    ToolCallDraft,
    provider_config,
    request_body,
    stream_completion,
)
from app.conversation.publication import Publication
from app.conversation.punctuation import without_em_dashes
from app.conversation.store import Attempt, ConversationStore, Fenced, StoreUnavailable
from app.core.config import Settings
from app.core.logging import get_logger
from app.services.analyst_budget import BudgetReservation, BudgetStoreUnavailable

MAX_REPLY_CHARS = 4_000
MAX_LOOKUPS_PER_ROUND = 3
FINALIZE_SECONDS = 5.0
GENERATION_MARGIN_SECONDS = 3.0

Emit = Callable[[str, dict[str, Any]], None]
logger = get_logger("knicksiq.conversation")


def lease_seconds(settings: Settings) -> float:
    return settings.analyst_deadline_seconds + FINALIZE_SECONDS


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
        self._route: str | None = None
        self._first_content_ms: float | None = None

    async def run(self) -> None:
        self._started = monotonic()
        status, reason, fenced = "interrupted", "unavailable", False
        generation = max(1.0, self.settings.analyst_deadline_seconds - GENERATION_MARGIN_SECONDS)
        try:
            async with asyncio.timeout(generation):
                status, reason = await self._generate()
        except Fenced:
            fenced = True
        except Stop as stop:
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
            route=self._route,
            evidence_available=bool(self.desk.facts),
            evidence_count=len(self.desk.facts),
            first_content_ms=self._first_content_ms,
            finalization_ms=round((monotonic() - self._started) * 1000, 3),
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
        sentence = without_em_dashes(sentence)
        if self.quality.continuations and sentence.strip() and sentence.strip() in self.text:
            return
        chunk = sentence if self.text else sentence.lstrip()
        if self.text and not self.text[-1].isspace() and not chunk[:1].isspace():
            chunk = " " + chunk
        whole = without_em_dashes(self.text + chunk)
        chunk = whole[len(self.text) :] if whole.startswith(self.text) else without_em_dashes(chunk)
        if not chunk:
            return
        if len(self.text) + len(chunk) > MAX_REPLY_CHARS:
            self.quality.truncated = True
            raise Stop("incomplete")
        await self.store.checkpoint(self.attempt, self.text + chunk)
        self.text += chunk
        self.emit("delta", {"request_id": self.attempt.request_id, "text": chunk})
        if self._first_content_ms is None:
            self._first_content_ms = round((monotonic() - self._started) * 1000, 3)

    async def _generate(self) -> tuple[str, str]:
        settings = self.settings
        config = provider_config(settings)
        if config is None:
            return "interrupted", "unavailable"

        def checking() -> None:
            if not self.quality.prefetch:
                self.quality.prefetch = True
                self.emit("checking", {"request_id": self.attempt.request_id})

        timeout = httpx.Timeout(settings.ai_request_timeout_seconds, connect=5.0)

        async def interpret(messages: list[dict[str, str]]) -> str:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                result, raw, _ = await self.call(
                    client, config, messages, False, private=True, exact=True
                )
            return raw if result.finish == "stop" and not result.tool_calls else ""

        plan = await topics.plan(
            self.attempt,
            self.desk,
            self.publication,
            settings.analyst_input_tokens,
            checking,
            interpret,
        )
        if isinstance(plan, str):
            self._route = "direct"
            await self._publish(plan)
            return "complete", ""
        self._route = plan.route
        messages = plan.messages
        refs = self.desk.answer_refs
        async with httpx.AsyncClient(
            timeout=timeout, trust_env=False, follow_redirects=False
        ) as client:
            if plan.route == "draft":
                if plan.checked:
                    await self._publish(plan.checked)
                else:
                    self.emit("checking", {"request_id": self.attempt.request_id})
                if not (reply := await compose(self, client, config, messages, plan.basis)):
                    return "interrupted", "incomplete"
                await self._publish(reply)
                return "complete", ""
            if plan.route == "play":

                async def private(messages: list[dict[str, Any]]) -> str:
                    result, raw, _ = await self.call(client, config, messages, False, private=True)
                    if result.finish != "stop" or result.tool_calls:
                        raise Stop("incomplete")
                    return raw

                checked = await tactics.investigate(
                    private,
                    messages,
                    self.attempt.history,
                    self.attempt.message,
                    plan.roster,
                    plan.previous,
                )
                if not checked:
                    return "interrupted", "incomplete"
                play, answer = checked
                self.desk.persisted_state(set())["play"] = play.model_dump(exclude_none=True)
                await self._publish(answer)
                return "complete", ""
            while True:
                offer_tools = (
                    plan.route == "conversation"
                    and self.quality.tool_rounds < settings.analyst_max_tool_rounds
                )
                completion, said, violation = await self.call(client, config, messages, offer_tools)
                if violation is not None:
                    self.quality.violations.append(violation.reason)
                    if self.quality.continuations >= STREAM_CONTINUATIONS:
                        return "interrupted", "incomplete"
                    self.quality.continuations += 1
                    if self.text:
                        messages.append({"role": "assistant", "content": self.text})
                    messages.append(
                        persona.continuation_note(violation, has_facts=bool(self.desk.facts))
                    )
                    continue
                if completion.tool_calls:
                    if plan.route == "clarification":
                        return "interrupted", "incomplete"
                    self.emit("checking", {"request_id": self.attempt.request_id})
                    await self.use_tools(completion, said, messages)
                    continue
                if completion.finish == "stop":
                    if not self.text or any(
                        self.desk.facts[ref].authority not in self.publication.shown for ref in refs
                    ):
                        return "interrupted", "incomplete"
                    return "complete", ""
                self.quality.truncated = True
                return "interrupted", "incomplete"

    async def call(
        self,
        client: httpx.AsyncClient,
        config: ProviderConfig,
        messages: list[dict[str, Any]],
        offer_tools: bool,
        *,
        private: bool = False,
        exact: bool = False,
    ) -> tuple[Completion, str, Violation | None]:
        if self.quality.calls >= self.settings.analyst_max_model_calls:
            raise Stop("incomplete")
        reservation = await BudgetReservation.reserve(self.settings.analyst_call_reservation_usd)
        if reservation is None:
            raise Stop("budget")
        self.quality.calls += 1
        completion = Completion()
        said = ""
        violation: Violation | None = None
        body = request_body(config, messages, [persona.LOOKUP_TOOL] if offer_tools else None)
        if exact:
            body["temperature"] = 0
        try:
            async with aclosing(stream_completion(client, config, body, completion)) as stream:
                async for text in stream:
                    said += text
                    if private:
                        if len(said) > MAX_REPLY_CHARS:
                            raise Stop("incomplete")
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

    async def use_tools(
        self, completion: Completion, said: str, messages: list[dict[str, Any]]
    ) -> None:
        self.quality.tool_rounds += 1
        messages.append(self._assistant_tools(said, completion.tool_calls))
        messages.extend(await self._answer(completion.tool_calls))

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
        return await self.desk.lookup(question, request=calculation(question, self.desk.state))
