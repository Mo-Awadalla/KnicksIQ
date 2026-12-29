"""Provider spending reservations and the release gates that need measured evidence."""

from __future__ import annotations

import asyncio
import shutil
import socket
import subprocess
from datetime import UTC, datetime

import pytest
from app.core.config import get_settings
from app.services import analyst_budget
from app.services.analyst_budget import BudgetReservation
from redis.asyncio import Redis


@pytest.fixture
async def local_redis(monkeypatch, tmp_path):
    binary = shutil.which("redis-server")
    if not binary:
        pytest.skip("redis-server is required for atomic concurrency integration tests")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    process = subprocess.Popen(
        [
            binary,
            "--bind",
            "127.0.0.1",
            "--port",
            str(port),
            "--save",
            "",
            "--appendonly",
            "no",
            "--dir",
            str(tmp_path),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    async def connection():
        return Redis.from_url(f"redis://127.0.0.1:{port}", socket_timeout=1)

    redis = await connection()
    try:
        for _ in range(100):
            try:
                await redis.ping()
                break
            except ConnectionError:
                await asyncio.sleep(0.01)
            except Exception:
                await asyncio.sleep(0.01)
        monkeypatch.setattr(analyst_budget, "_redis", connection)
        yield redis
    finally:
        await redis.aclose()
        process.terminate()
        process.wait(timeout=5)


async def test_atomic_budget_starts_a_missing_month_at_zero(local_redis, monkeypatch):
    monkeypatch.setattr(get_settings(), "openrouter_monthly_cutoff_usd", 0.08)
    key = f"ai-budget:{datetime.now(UTC):%Y-%m}"
    assert await local_redis.get(key) is None
    attempts = await asyncio.gather(*[BudgetReservation.reserve(0.02) for _ in range(12)])
    accepted = [r for r in attempts if r is not None]
    assert len(accepted) == 4
    assert float(await local_redis.get(key)) == pytest.approx(0.08)
    await accepted[0].settle(None)
    assert float(await local_redis.get(key)) == pytest.approx(0.08)
    await accepted[0].settle(0.005)
    await accepted[0].settle(0)
    assert float(await local_redis.get(key)) == pytest.approx(0.065)
    await local_redis.delete(key)
    assert await BudgetReservation.reserve(0.001) is not None


def test_release_gates_require_actual_metrics_and_human_labels():
    from app.evaluation.analyst_evaluation import release_gates

    assert not any(release_gates({}).values())
    gates = release_gates(
        {
            "normal_llm_completion": 0.94,
            "unsupported_claims": 0,
            "reviewed_answers": 0,
            "unsupported_challenges_accepted": 0,
            "human_labelled_challenges": 0,
            "warm_ordinary_p95_ms": 15001,
        }
    )
    assert not gates["normal_llm_completion"]
    assert not gates["heldout_reviewer"]
    assert not gates["unsupported_claims"]
    assert not gates["latency"]
