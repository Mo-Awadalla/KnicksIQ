from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from contextlib import aclosing
from time import monotonic
from typing import Any

import httpx
from app.conversation import writer
from app.conversation.provider import (
    Completion,
    ProviderConfig,
    ProviderError,
    provider_config,
    request_body,
    stream_completion,
)
from app.conversation.punctuation import without_em_dashes
from app.conversation.store import Attempt, ConversationStore, Fenced, StoreUnavailable
from app.core.config import Settings
from app.core.db import AsyncSessionLocal
from app.core.logging import get_logger
from app.services.analyst_budget import BudgetReservation, BudgetStoreUnavailable
from app.stats.course import course
from app.stats.exact import exact
from app.stats.facts import found
from app.stats.plan import Plan, dump
from app.stats.planner import Asked, Outcome, investigate
from app.stats.sheet import sheet
from app.stats.store import archive, published
from app.stats.story import story
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

MAX_REPLY_CHARS = 4_000
MAX_PLANS = 5
FINALIZE_SECONDS = 5.0
GENERATION_MARGIN_SECONDS = 3.0

Emit = Callable[[str, dict[str, Any]], None]
logger = get_logger("knicksiq.conversation")


def lease_seconds(settings: Settings) -> float:
    return settings.analyst_deadline_seconds + FINALIZE_SECONDS


class Stop(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Turn:
    def __init__(self, store: ConversationStore, attempt: Attempt, settings: Settings, emit: Emit):
        self.store, self.attempt, self.settings, self.emit = store, attempt, settings, emit
        # Which calculation answered each earlier message, so a follow-up can change it.
        self.plans: dict[str, Any] = dict(attempt.facts_state.get("plans") or {})
        self.text = ""
        self.calls = 0
        self.corrected: list[str] = []
        self._facts = 0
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
                    {"plans": self.plans} if status == "complete" else None,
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
        logger.info(
            "conversation.turn",
            command_id=request_id,
            route=self._route,
            evidence_available=bool(self._facts),
            evidence_count=self._facts,
            first_content_ms=self._first_content_ms,
            finalization_ms=round((monotonic() - self._started) * 1000, 3),
            outcome=outcome,
            reason=reason if status == "interrupted" else None,
            calls=self.calls,
            corrections=len(self.corrected),
            reply_chars=len(self.text),
        )

    async def _publish(self, text: str) -> None:
        text = without_em_dashes(text)[:MAX_REPLY_CHARS]
        await self.store.checkpoint(self.attempt, text)
        self.text = text
        self.emit("delta", {"request_id": self.attempt.request_id, "text": text})
        self._first_content_ms = round((monotonic() - self._started) * 1000, 3)

    def _asked(self) -> list[Asked]:
        asked = []
        for past in self.attempt.history[-MAX_PLANS:]:
            plan = None
            if saved := self.plans.get(past.id):
                try:
                    plan = Plan.model_validate(saved)
                except ValidationError:
                    # Saved by an earlier release whose plans read differently.
                    logger.info("conversation.plan_retired")
            if past.reply.status == "complete":
                asked.append(Asked(past.message, plan, past.reply.text))
        return asked

    def _remember(self, outcome: Outcome) -> None:
        if outcome.plan:
            self.plans[self.attempt.exchange_id] = json.loads(dump(outcome.plan))
        recent = {past.id for past in self.attempt.history[-MAX_PLANS:]}
        recent.add(self.attempt.exchange_id)
        self.plans = {key: plan for key, plan in self.plans.items() if key in recent}

    async def _generate(self) -> tuple[str, str]:
        config = provider_config(self.settings)
        if config is None:
            return "interrupted", "unavailable"
        self.emit("checking", {"request_id": self.attempt.request_id})
        try:
            async with AsyncSessionLocal() as db:
                releases = await published(db)
                if not releases:
                    raise Stop("unavailable")
                # One archive for the whole turn, and no connection held while the model writes.
                data = await archive(db, releases)
        except SQLAlchemyError as exc:
            logger.warning("conversation.archive_unavailable", error_type=type(exc).__name__)
            raise Stop("unavailable") from exc
        timeout = httpx.Timeout(self.settings.ai_request_timeout_seconds, connect=5.0)
        async with httpx.AsyncClient(
            timeout=timeout, trust_env=False, follow_redirects=False
        ) as client:

            async def plan(messages: list[dict[str, str]]) -> str:
                return await self._call(client, config, messages, temperature=0.0)

            outcome = await investigate(plan, data, self.attempt.message, self._asked())
            self._route = outcome.kind
            self._remember(outcome)
            if outcome.kind == "ask":
                await self._publish(outcome.message)
                return "complete", ""
            facts, account, counted = None, "", ""
            if outcome.plan and outcome.result:
                if game := course(data, outcome.plan, outcome.result):
                    account = story(data, game)
                    counted = exact(game, outcome.plan.exact)
                facts = found(outcome.plan, outcome.result, data.current)
                self._facts = len(facts.facts)
            opinion = outcome.kind in {"none", "failed", "cannot"} or bool(
                outcome.plan and outcome.plan.opinion
            )
            season = data.seasons[data.current]
            brief = writer.Brief(
                outcome,
                facts,
                sheet(data) if opinion else None,
                sorted(season.players("NYK")),
                sorted({name for past in data.seasons.values() for name in past.players("NYK")}),
                season.span(),
                account,
                counted,
            )

            async def compose(messages: list[dict[str, str]]) -> str:
                # A stat answer needs no flair. A take reads better with some.
                return await self._call(
                    client, config, messages, temperature=0.7 if opinion else 0.2
                )

            reply, self.corrected = await writer.write(
                compose, brief, self.attempt.history, self.attempt.message
            )
            await self._publish(reply)
            return "complete", ""

    async def _call(
        self,
        client: httpx.AsyncClient,
        config: ProviderConfig,
        messages: list[dict[str, str]],
        *,
        temperature: float,
    ) -> str:
        if self.calls >= self.settings.analyst_max_model_calls:
            raise Stop("incomplete")
        reservation = await BudgetReservation.reserve(self.settings.analyst_call_reservation_usd)
        if reservation is None:
            raise Stop("budget")
        self.calls += 1
        completion = Completion()
        said = ""
        body = request_body(config, messages, temperature)
        try:
            async with aclosing(stream_completion(client, config, body, completion)) as stream:
                async for text in stream:
                    said += text
                    if len(said) > MAX_REPLY_CHARS:
                        break
        finally:
            await reservation.settle(completion.cost)
        return said
