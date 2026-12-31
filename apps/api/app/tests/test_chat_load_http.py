"""Real public streams, local PostgreSQL/Redis, and a loopback provider, never paid traffic."""

import asyncio
import json
import sys
from pathlib import Path

import pytest
from app.services.release_evidence import validate_record
from app.tests.support.chat_client import plan, plan_call, state, text_call
from app.tests.support.conversation_runtime import ConversationRuntime
from app.tests.test_release_evidence import _complete_record

ROOT = Path(__file__).resolve().parents[4]


def test_readiness_only_timings_cannot_certify_chat(tmp_path):
    record = _complete_record(tmp_path)
    item = record["checks"]["warm_load"]
    assert item["metrics"]["concurrency"] == 10
    item.update(record["checks"]["backend"])
    assert any("warm_load" in issue for issue in validate_record(record, tmp_path))


@pytest.mark.parametrize("outage", [False, True])
async def test_load_uses_actual_followups_and_cannot_dilute_failed_turns(tmp_path, outage):
    api_log = tmp_path / "turns.log"
    report = tmp_path / "report.json"
    with api_log.open("w") as log:
        runtime = ConversationRuntime(
            tmp_path, overrides={"LOG_JSON": "true"}, output_fd=log.fileno()
        )
        try:
            await runtime.start()
            # One warm-up and ten stat questions, then ten follow-ups that need no figure.
            points = {
                "queries": [
                    {
                        "id": "a",
                        "rows": "player_games",
                        "where": ["player in ['Brunson', 'Towns']"],
                        "select": {"points": "sum(points)"},
                    }
                ]
            }
            calls: list[dict] = [plan_call(points) for _ in range(11)]
            calls += [text_call("They have {a.points} points together.") for _ in range(11)]
            opinions: list[dict] = [text_call("I'd stick with this group and let them play.")] * 10
            if outage:
                opinions[0] = {"status": 503}
            await plan(runtime, calls + opinions)
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "tools.release.stress",
                "--base-url",
                runtime.base_url,
                "--data-version",
                "analytics-test",
                "--local-https-proxy",
                "--rehearsal",
                "--turn-log",
                str(api_log),
                "--output",
                str(report),
                cwd=ROOT,
            )
            assert await asyncio.wait_for(process.wait(), timeout=30) == int(outage)
            result = json.loads(report.read_bytes())
            assert result["mode"] == "rehearsal"
            metrics = result["metrics"]
            assert metrics["archive_requests"] == metrics["analyst_requests"] == 10
            assert metrics["requests"] == 20
            assert metrics["error_rate"] == (0.05 if outage else 0)
            assert metrics["analyst_error_rate"] == (0.1 if outage else 0)
            assert metrics["archive_error_rate"] == 0
            assert result["passed"] is (not outage)
            for group in ("archive", "analyst"):
                assert 0 < metrics[group + "_first_p95_ms"] <= metrics[group + "_p95_ms"]
            seen = await state(runtime)
            assert len(seen["plan_requests"]) == 21
            assert len(seen["requests"]) == 21
            requests = seen["requests"][11:]
            assert all(any(m["role"] == "assistant" for m in r["messages"]) for r in requests)
            assert len({r["messages"][-1]["content"] for r in requests}) > 1
            assert all(r["messages"][-1]["content"] not in report.read_text() for r in requests)
        finally:
            await runtime.stop()
