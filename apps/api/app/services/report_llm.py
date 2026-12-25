"""LLM adapter — abstract base + a deterministic mock.

The mock generates a report by templating the actual game data:
real scoring runs, real bad stretches, real play-by-play snippets.
It produces a structured Postgame Autopsy without calling an LLM,
which keeps the system deterministic in dev and tests.

To swap in a real LLM, subclass `LLMAdapter` and inject it.
"""

from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from typing import Any

from app.conversation.provider import IGNORED_HOSTS
from app.core.config import get_settings


class LLMAdapter(ABC):
    """Interface for a report-generating LLM."""

    max_tokens: int = 500
    timeout_seconds: float = 20
    response_schema: dict[str, Any] | None = None
    last_metadata: dict[str, Any] = {}
    stage: str = "report_llm"

    @abstractmethod
    async def generate(self, *, system: str, user: str) -> str:
        """Return the raw LLM response. Implementations should return JSON."""


class MockLLMAdapter(LLMAdapter):
    """Deterministic, template-based report generator.

    Given the structured context (game summary + runs + bad stretches +
    snippets), it produces a JSON report. The output is intentionally
    bland but factually correct — the structure is what matters for
    Phase 5; the prose quality arrives when a real LLM is wired in.
    """

    async def generate(self, *, system: str, user: str) -> str:
        ctx = json.loads(user)
        return json.dumps(_build_report(ctx))


class OpenAICompatibleLLMAdapter(LLMAdapter):
    """Minimal OpenAI-compatible chat completions adapter."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float = 20.0,
        response_format_json: bool = True,
        max_tokens: int = 500,
        reasoning_effort: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.response_format_json = response_format_json
        self.max_tokens = max_tokens
        self.reasoning_effort = reasoning_effort
        self.response_schema: dict[str, Any] | None = None
        self.last_metadata: dict[str, Any] = {}

    async def generate(self, *, system: str, user: str) -> str:
        import asyncio

        return await asyncio.to_thread(self._generate_sync, system, user)

    def _generate_sync(self, system: str, user: str) -> str:
        from app.evaluation.provider_guard import require_run_guard

        guard = require_run_guard()
        payload_body: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0,
            "max_tokens": self.max_tokens,
        }
        if "openrouter.ai" in self.base_url:
            # The configured OpenRouter account is allowed to use providers that
            # collect data. Keep fallbacks enabled, while requiring parameter
            # support below whenever a structured response is requested.
            payload_body["provider"] = {
                "allow_fallbacks": True,
                "sort": "latency",
                "ignore": IGNORED_HOSTS,
            }
            if self.reasoning_effort is not None:
                payload_body["reasoning"] = {"effort": self.reasoning_effort}
        elif self.reasoning_effort is not None and self.model.startswith("deepseek-"):
            payload_body["thinking"] = {
                "type": "disabled" if self.reasoning_effort == "none" else "enabled"
            }
            if self.reasoning_effort != "none":
                payload_body["reasoning_effort"] = self.reasoning_effort
        if self.response_schema is not None:
            payload_body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "analyst", "strict": True, "schema": self.response_schema},
            }
            if "openrouter.ai" in self.base_url:
                payload_body["provider"]["require_parameters"] = True
        elif self.response_format_json:
            payload_body["response_format"] = {"type": "json_object"}
            if "openrouter.ai" in self.base_url:
                payload_body["provider"]["require_parameters"] = True
        if guard is not None:
            guard.prepare(payload_body)
        payload = json.dumps(payload_body).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=payload,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        admitted_seq = 0
        if guard is not None:
            admitted_seq = guard.admit(
                stage=self.stage, model=self.model, base_url=self.base_url, request=payload
            )
        try:
            with _open_provider(
                req, guarded=guard is not None, timeout=self.timeout_seconds
            ) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace").strip()
            if not detail:
                detail = str(exc.reason)
            raise RuntimeError(
                f"AI provider request failed (HTTP {exc.code}): {detail[:1000]}"
            ) from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"AI provider request failed: {exc}") from exc
        if not isinstance(body, dict):
            raise RuntimeError("AI provider returned a non-object response")
        if guard is not None:
            guard.settle(admitted_seq, body.get("usage"))
        if body.get("error") is not None:
            detail = json.dumps(body["error"], ensure_ascii=False)
            raise RuntimeError(f"AI provider returned an error: {detail[:1000]}")
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            detail = json.dumps(body, ensure_ascii=False)
            raise RuntimeError(f"AI provider response omitted choices: {detail[:1000]}")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise RuntimeError("AI provider response omitted message content")
        self.last_metadata = {key: body.get(key) for key in ("id", "model", "provider", "usage")}
        return content


class _RefuseRedirects(urllib.request.HTTPRedirectHandler):
    """A guarded run never follows a redirect: it could leave the approved origin."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str):
        raise RuntimeError(
            f"AI provider answered {code} redirect to {newurl}; a guarded run never follows it"
        )


def _guarded_opener() -> urllib.request.OpenerDirector:
    """Guarded calls reject every redirect class and ignore inherited proxy settings."""
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=_ssl_context()),
        _RefuseRedirects(),
    )


def _open_provider(request: urllib.request.Request, *, guarded: bool, timeout: float):
    """The only provider transport. Ordinary production keeps its current defaults."""
    if not guarded:
        return urllib.request.urlopen(request, timeout=timeout, context=_ssl_context())
    return _guarded_opener().open(request, timeout=timeout)


def get_llm_adapter(*, response_format_json: bool = True) -> LLMAdapter:
    settings = get_settings()
    if getattr(settings, "test_mode", False):
        return MockLLMAdapter()
    if settings.ai_provider.lower() in {"mock", "none", "disabled"}:
        return MockLLMAdapter()
    if not settings.ai_api_key:
        return MockLLMAdapter()
    return OpenAICompatibleLLMAdapter(
        base_url=settings.ai_base_url,
        api_key=settings.ai_api_key,
        model=settings.ai_chat_model,
        timeout_seconds=settings.ai_request_timeout_seconds,
        response_format_json=response_format_json,
        max_tokens=getattr(settings, "rag_generation_max_output_tokens", 500),
        reasoning_effort=settings.ai_reasoning_effort,
    )


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi
    except ImportError:
        return ssl.create_default_context()
    return ssl.create_default_context(cafile=certifi.where())


def _build_report(ctx: dict[str, Any]) -> dict[str, Any]:
    """Build a structured report from the assembled context."""
    game = ctx["game"]
    runs: list[dict] = ctx.get("scoring_runs", [])
    stretches: list[dict] = ctx.get("bad_stretches", [])

    home = game["home_team_id"]
    away = game["away_team_id"]
    home_score = game["home_score"]
    away_score = game["away_score"]
    margin = home_score - away_score
    winner = home if margin > 0 else away

    # Turning point: the worst opponent run, if any, else the best Knicks run.
    opponent_runs = [r for r in runs if r["team_id"] != "NYK" and r["score_delta"] >= 6]
    knicks_runs = [r for r in runs if r["team_id"] == "NYK" and r["score_delta"] >= 6]
    opponent_runs.sort(key=lambda r: -r["score_delta"])
    knicks_runs.sort(key=lambda r: -r["score_delta"])

    if opponent_runs:
        op = opponent_runs[0]
        turning_point = (
            f"{op['team_id']} went on a {op['points_for']}-{op['points_against']} run "
            f"in Q{op['period']} from {op['start_clock']} to {op['end_clock']} — "
            f"this stretch was decisive."
        )
    elif knicks_runs:
        op = knicks_runs[0]
        turning_point = (
            f"Knicks' {op['points_for']}-{op['points_against']} run in Q{op['period']} "
            f"from {op['start_clock']} to {op['end_clock']} set the tone."
        )
    else:
        turning_point = "No decisive scoring run emerged from the play-by-play."

    # Worst Knicks stretch.
    worst = stretches[0] if stretches else None
    if worst:
        worst_stretch = (
            f"Q{worst['period']} {worst['start_clock']}-{worst['end_clock']}: "
            f"{worst['summary']} (causes: {', '.join(worst['likely_causes'])})"
        )
    else:
        worst_stretch = "No clear bad stretch was identified."

    # Best Knicks stretch.
    if knicks_runs:
        best = knicks_runs[0]
        best_stretch = (
            f"Knicks' {best['points_for']}-{best['points_against']} run in "
            f"Q{best['period']} ({best['start_clock']}-{best['end_clock']}) "
            f"was the most productive stretch."
        )
    else:
        best_stretch = "No standout Knicks run was identified."

    # Adjustments.
    adjustments = []
    if any(
        "drought" in (s.get("summary", "") + " ".join(s.get("likely_causes", []))).lower()
        for s in stretches
    ):
        adjustments.append(
            "Earlier ball movement to break offensive droughts — consider running a higher tempo."
        )
    if any("turnovers" in " ".join(s.get("likely_causes", [])).lower() for s in stretches):
        adjustments.append("Reduce live-ball turnovers through simplified half-court sets.")
    if not adjustments:
        adjustments.append("Maintain the current rotation; no glaring adjustments needed.")

    summary = (
        f"{winner} won {max(home_score, away_score)}-{min(home_score, away_score)} on "
        f"{game.get('game_date', 'an unspecified date')}. "
        f"{'Margin: ' + str(abs(margin)) + '.' if abs(margin) > 0 else ''}"
    )

    return {
        "title": f"Postgame Autopsy: {home} vs {away}",
        "summary": summary,
        "turning_point": turning_point,
        "best_stretch": best_stretch,
        "worst_stretch": worst_stretch,
        "player_notes": [
            "Player-level analysis requires richer box score data (Phase 6+).",
        ],
        "suggested_adjustments": adjustments,
    }
