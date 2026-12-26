from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.conversation.basketball import team_context
from app.conversation.date_wording import spell_out_dates
from app.conversation.event_window import event_window
from app.conversation.fact_projection import game_entities, project
from app.conversation.fact_text import bounded, clarification_question, grouped_claim
from app.conversation.insights import (
    analysis_result,
    answer_refs,
    discussion_anchor,
    followup_comparison,
    sample_detail,
)
from app.conversation.measure_sets import measure_answer
from app.conversation.metric_context import metric_followup
from app.conversation.publication import PublishedClaim
from app.conversation.season_compare import compare_seasons
from app.conversation.season_facts import PlayerSeason
from app.conversation.season_request import (
    coverage_answer,
    lookup_seasons,
    published,
    resolve_seasons,
    season_context_prefix,
)
from app.core.db import AsyncSessionLocal
from app.core.logging import get_logger
from app.models.dataset_release import DatasetRelease
from app.services.analyst_citations import collection, priority, requested_sources
from app.services.analyst_dispatch import season_matches
from app.services.analyst_tools import AnalystTools
from app.services.evidence_contracts import Evidence, ToolCall, ToolResult
from app.services.player_identity import player_aliases
from app.services.query_operations import RANKING_OPERATIONS, normalize_text
from app.services.team_aliases import TEAM_ALIASES
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

MAX_QUESTION_CHARS = 300
MAX_FACTS_PER_LOOKUP = 8
MAX_NARRATIVE_FACTS = 3
MAX_NARRATIVE_CHARS = 280
PERSISTED_STATE_KEYS = (
    "scope",
    "scope_origin",
    "release",
    "comparison",
    "sample",
    "short_average",
    "delivered_fact_ids",
    "last_subjects",
    "measure_set",
    "game_selection",
    "measure_leader",
    "season_comparison",
)
UNAVAILABLE = {"status": "unavailable", "message": "Exact season data is unavailable right now."}

_NARRATIVE = re.compile(
    r"\b(?:play[- ]by[- ]play|possessions?|recaps?|reports?|what happened|describe|explain|"
    r"walk me through|tell the story|moment|sequence|comeback|clutch|late in|"
    r"final (?:minute|seconds?))\b",
    re.IGNORECASE,
)
_DISCOVERY = re.compile(
    r"\b(?:interesting|surprising|notable|fun|another|different player)\b", re.IGNORECASE
)
_STATUS = {
    "ok": "found",
    "incomplete_coverage": "found",
    "ambiguous_entity": "ambiguous",
    "no_matching_results": "not_found",
    "unsupported_metric_or_scope": "unsupported",
    "dependency_failure": "unavailable",
}

logger = get_logger("knicksiq.conversation.facts")


class FactDesk:
    def __init__(self, season: str, state: dict[str, Any], evidence_budget: int, request_id: str):
        self.season = season
        self.request_id = request_id
        self.state = {key: state[key] for key in PERSISTED_STATE_KEYS if key in state}
        self._topic: dict[str, Any] = {"scope": {}}
        self._anchors: dict[str, dict[str, Any]] = {}
        self.budget = evidence_budget
        self.facts: dict[str, PublishedClaim] = {}
        self.answer_refs: list[str] = []
        self.clarification: str | None = None
        self.leader: str | None = None
        self.lexicon: dict[str, frozenset[str]] = {}
        self._team_aliases()
        self._references: dict[tuple[str, str], str] = {}
        self.lookups = 0
        self._session: AsyncSession | None = None
        self._releases: tuple[DatasetRelease, ...] | None = None

    def persisted_state(self, shown: set[str] | None = None) -> dict[str, Any]:
        if shown is None:
            return self.state
        return next(
            (state for key, state in reversed(self._anchors.items()) if key in shown),
            self._topic,
        )

    async def close(self) -> None:
        if self._session is not None:
            session, self._session = self._session, None
            await session.close()

    async def _open(self) -> tuple[AsyncSession, tuple[DatasetRelease, ...]]:
        if self._session is None:
            self._session = AsyncSessionLocal()
        if self._releases is None:
            self._releases = await published(self._session)
        return self._session, self._releases

    async def season_context(self, message: str) -> tuple[str, tuple[PlayerSeason, ...]]:
        try:
            db, releases = await self._open()
            plan = resolve_seasons(releases, message, self.state)
            if plan.releases:
                release = plan.releases[0]
                self.season = release.season
                text, self._topic, players = await team_context(db, release, message)
                prefix = await season_context_prefix(db, release, releases[0].season)
                return prefix + text, players
            return plan.message, ()
        except SQLAlchemyError as exc:
            logger.warning("conversation.roster_unavailable", error_type=type(exc).__name__)
        finally:
            await self.close()
            self._releases = None
        return "", ()

    def _alias(self, alias: str, identity: str) -> None:
        normalized = normalize_text(alias)
        if normalized:
            self.lexicon[normalized] = self.lexicon.get(normalized, frozenset()) | {identity}

    def _team_aliases(self) -> None:
        path = Path(__file__).resolve().parents[1] / "core" / "seed" / "teams.json"
        for team in json.loads(path.read_text(encoding="utf-8")):
            identity = f"team:{team['id']}"
            for alias in (
                team["id"],
                team["abbreviation"],
                team["name"],
                team["city"],
                f"{team['city']} {team['name']}",
            ):
                self._alias(alias, identity)
        for alias, team_id in TEAM_ALIASES.items():
            self._alias(alias, f"team:{team_id}")

    def _register(self, claim: PublishedClaim) -> str | None:
        key = (claim.text, claim.authority)
        existing = self._references.get(key)
        if existing is not None:
            return existing
        cost = len(claim.text.encode())
        if cost > self.budget:
            return None
        self.budget -= cost
        ref = f"f{len(self.facts) + 1}"
        self.facts[ref] = claim
        self._references[key] = ref
        return ref

    def _direct(
        self, claim: PublishedClaim, anchor: dict[str, Any], leader: str | None = None
    ) -> dict[str, Any]:
        ref = self._register(claim)
        if not ref:
            return {"status": "limit", "message": "No room for the complete measure set."}
        self._anchors[claim.authority] = self.state = anchor
        if self.lookups == 1:
            self.answer_refs = [ref]
            self.leader = leader
        return {"status": "found", "facts": [{"ref": ref, "text": claim.text}]}

    async def lookup(self, question: str) -> dict[str, Any]:
        question = spell_out_dates(" ".join(question.split())[:MAX_QUESTION_CHARS])
        if not question:
            return {"status": "error", "error": "invalid arguments: a question is required"}
        self.lookups += 1
        try:
            session, releases = await self._open()
            if not releases:
                return UNAVAILABLE
            plan = await lookup_seasons(session, releases, question, self.state)
            if not plan.releases:
                self.clarification = plan.message
                return {"status": "ambiguous", "message": plan.message}
            if len(plan.releases) == 2:
                result = await compare_seasons(
                    session, plan.releases, plan.question, plan.state, self.request_id
                )
                if result is not None:
                    return self._direct(*result)
                self.clarification = (
                    "Which player or team stat should I compare across those seasons?"
                )
                return {"status": "ambiguous", "message": self.clarification}
            release = plan.releases[0]
            self.season = release.season
            question = plan.question
            self.state = dict(plan.state)
            if self.state.get("release") != release.version:
                self.state = {
                    "scope": {"player_ids": self.state.get("scope", {}).get("player_ids", [])}
                }
            tools = AnalystTools(session, release, question, self.season, dict(self.state))
            await tools.prepare()
            tools.request_id = self.request_id
            if coverage := await coverage_answer(tools, releases, self.state):
                return self._direct(*coverage)
            players = {player.id: player for _, player in tools.rows}
            for player in players.values():
                for alias in player_aliases(player.full_name):
                    self._alias(alias, f"player:{player.id}")
            if answer := await measure_answer(tools, self.state):
                return self._direct(answer.claim, answer.anchor, answer.leader)
            followup = await metric_followup(tools, self.state)
            if isinstance(followup, ToolResult):
                return self._outcome(tools, followup)
            detail, anchor = followup or (sample_detail(tools, self.state), self.state)
            if detail:
                return self._direct(detail, anchor)
            result = await followup_comparison(tools, self.state)
            if result is None:
                result = await lookup_result(tools, request_id=self.request_id)
            grouped = grouped_claim(tools, result, self.state)
            outcome = self._outcome(tools, result, grouped)
            if outcome["status"] == "ambiguous" and self.lookups == 1:
                self.clarification = await clarification_question(tools, result)
            if outcome["status"] == "found":
                for fact in outcome["facts"]:
                    claim = self.facts[fact["ref"]]
                    self._anchors[claim.authority] = discussion_anchor(tools, result, claim)
                refs = [fact["ref"] for fact in outcome["facts"]]
                self.state = self._anchors[self.facts[refs[0]].authority]
                if self.lookups == 1:
                    self.answer_refs = answer_refs(tools, result, self.facts, grouped)
                    if len(result.claims) == 1 and result.claims[0].metric_id.endswith(":leader"):
                        leader = result.claims[0].value
                        if isinstance(leader, dict):
                            self.leader = leader["name"]
            return outcome
        except Exception as exc:
            logger.warning("conversation.lookup_failed", error_type=type(exc).__name__)
            await self.close()
            self._releases = None
            return UNAVAILABLE

    @staticmethod
    def _call(tools: AnalystTools, question: str) -> ToolCall:
        scope = tools.scope
        sources = requested_sources(question)
        season_summary = (
            scope is not None
            and not scope.requires_clarification
            and scope.operation is None
            and not scope.player_ids
            and not scope.periods
            and not scope.game_ids
            and re.search(r"\bseason\b", question, re.I) is not None
            and re.search(r"\b(?:what happened|summari[sz]e|season summary)\b", question, re.I)
            is not None
        )
        if sources or (_NARRATIVE.search(question) and not season_summary):
            return ToolCall(name="search_archive", question=question)
        if _DISCOVERY.search(question):
            return ToolCall(name="discover_facts", question=question)
        if scope is not None and scope.player_ids and scope.comparison is None:
            return ToolCall(name="get_player_stats", question=question)
        return ToolCall(name="get_team_stats", question=question, aggregation="total")

    def _outcome(
        self, tools: AnalystTools, result: ToolResult, grouped: PublishedClaim | None = None
    ) -> dict[str, Any]:
        status = _STATUS[result.status]
        event_window = any(claim.metric_id == "event_window" for claim in result.claims)
        numeric = (
            [grouped]
            if grouped
            else [
                project(tools, claim)
                for claim in result.claims
                if claim.metric_id != "event_window"
            ]
        )
        narrative = [
            item
            for item in result.evidence
            if collection(item) in {"reports", "possessions"}
            and (not event_window or isinstance(item.metadata.get("event_sequence"), int))
        ]
        reserved_count = 0
        coverage_note = ""
        if event_window:
            total_events = len(narrative)
            complete_events = [item for item in narrative if len(item.text) <= MAX_NARRATIVE_CHARS]
            window = result.scope.get("event_window", {}) if result.scope else {}
            selection = window.get("selection") if isinstance(window, dict) else None
            if selection == "last":
                narrative = complete_events[-MAX_NARRATIVE_FACTS:]
                direction = "final"
            else:
                narrative = complete_events[:MAX_NARRATIVE_FACTS]
                direction = "first"
            omitted = total_events - len(narrative)
            if omitted:
                coverage_note = (
                    f"Only the {direction} {len(narrative)} complete plays are checked; "
                    f"{omitted} other matching events are not shown."
                )
            if not narrative and total_events:
                coverage_note = (
                    "The matching play is too long to include as one complete checked event."
                )
        else:
            reserved = priority(tools.question, narrative)
            narrative = reserved + [item for item in narrative if item not in reserved]
            reserved_count = min(len(reserved), len(narrative))
            narrative = narrative[:MAX_NARRATIVE_FACTS]
        descriptions = [
            self._evidence_claim(tools, item, event_atom=event_window) for item in narrative
        ]
        slots = MAX_FACTS_PER_LOOKUP - len(descriptions)
        if event_window:
            statements = descriptions + numeric[:slots]
        else:
            statements = (
                descriptions[:reserved_count] + numeric[:slots] + descriptions[reserved_count:]
            )
        facts = []
        for claim in statements:
            ref = self._register(claim)
            if ref is None:
                break
            facts.append({"ref": ref, "text": claim.text})
        if status == "found" and facts:
            body: dict[str, Any] = {"status": "found", "facts": facts}
            messages = [coverage_note] if coverage_note else []
            if result.status == "incomplete_coverage":
                messages.append(bounded(result.message, 200))
            if messages:
                body["message"] = " ".join(messages)[:200]
            return body
        if status == "found":
            status = "limit" if statements or (event_window and narrative == []) else "not_found"
        return_body: dict[str, Any] = {
            "status": status,
            "message": bounded(coverage_note or result.message, 200),
        }
        if result.choices:
            return_body["choices"] = [bounded(choice, 60) for choice in result.choices[:8]]
        return return_body

    def _evidence_claim(
        self, tools: AnalystTools, item: Evidence, *, event_atom: bool = False
    ) -> PublishedClaim:
        game_ids = frozenset({item.game_id}) if item.game_id is not None else frozenset()
        player_id = item.metadata.get("player_id")
        return PublishedClaim(
            authority=item.evidence_id,
            text=(
                item.text
                if event_atom and isinstance(item.metadata.get("event_sequence"), int)
                else self._narrative(tools, item.text, item.game_id)
            ),
            subject=f"player:{player_id}" if isinstance(player_id, int) else None,
            game_ids=game_ids,
            game_entities=game_entities(tools, game_ids),
        )

    def _narrative(self, tools: AnalystTools, text: str, game_id: int | None) -> str:
        game = next((item for item in tools.games if item.id == game_id), None)
        where = (
            f"the {game.game_date} {game.away_team_id} at {game.home_team_id} game"
            if game is not None
            else f"a {tools.release.season} game"
        )
        return f"From {where}: {bounded(text, MAX_NARRATIVE_CHARS)}"


async def lookup_result(tools: AnalystTools, *, request_id: str) -> ToolResult:
    tools.request_id = request_id
    result = await analysis_result(tools)
    if result is not None:
        return result
    result = await event_window(tools)
    if result is None:
        call = FactDesk._call(tools, tools.question)
        scope = tools.scope
        assert scope is not None
        if (
            call.name != "search_archive"
            or scope.requires_clarification
            or scope.operation_reason
            or not season_matches(tools)
        ):
            return await tools.execute(call)
        selection = None
        if scope.operation in RANKING_OPERATIONS:
            selection = await tools.execute(
                ToolCall(name="get_team_stats", question=tools.question, aggregation="total")
            )
            if selection.status != "ok" or not selection.claims:
                return selection
            selected_ids = {
                game_id for claim in selection.claims for game_id in (claim.game_ids or [])
            }
            games = [game for game in tools.games if game.id in selected_ids]
        else:
            games = tools.selected_games(scope)
        if not games:
            return ToolResult(
                status="no_matching_results",
                message="No archived games match this narrative scope; "
                "missing evidence is not absence.",
            )
        try:
            result = await tools.search(
                call,
                scope,
                games,
                collections=requested_sources(tools.question)
                or frozenset({"reports", "possessions"}),
            )
        except Exception as exc:
            result = ToolResult(
                status="dependency_failure",
                message="Narrative evidence is temporarily unavailable.",
                scope={"error_type": type(exc).__name__},
            )
        if selection is not None:
            result = result.model_copy(
                update={
                    "claims": selection.claims,
                    "evidence": selection.evidence + result.evidence,
                    "status": result.status if result.evidence else "incomplete_coverage",
                    "message": (
                        f"{selection.message} {result.message}"
                        if result.evidence
                        else f"{selection.message} No narrative explanation is available. "
                        f"{result.message}"
                    ),
                }
            )
    for item in result.evidence:
        tools.evidence[item.evidence_id] = item
        tools.issued_evidence_ids.add(item.evidence_id)
        tools.issued_evidence_ids.update(item.metadata.get("source_evidence_ids", []))
    return result
