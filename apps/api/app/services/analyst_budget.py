"""Atomic reservations against a resettable monthly Redis ledger.

The recorded owner policy starts a missing ledger at zero for availability.
Restarts or LRU eviction can reopen spending within the same month, so the
application cutoff is not a durable monthly billing limit.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from app.core.config import get_settings
from app.core.logging import get_logger
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

logger = get_logger("knicksiq.budget")

_RESERVE = """
local total = redis.call('GET', KEYS[1])
if not total then total = '0' end
if redis.call('HEXISTS', KEYS[2], ARGV[1]) == 1 then return 0 end
if tonumber(total) + tonumber(ARGV[2]) > tonumber(ARGV[3]) then return 0 end
redis.call('INCRBYFLOAT', KEYS[1], ARGV[2])
redis.call('PERSIST', KEYS[1])
redis.call('HSET', KEYS[2], ARGV[1], ARGV[2])
return 1
"""
_SETTLE = """
local reserved = redis.call('HGET', KEYS[2], ARGV[1])
if not reserved or not redis.call('GET', KEYS[1]) then return 0 end
redis.call('INCRBYFLOAT', KEYS[1], tonumber(ARGV[2]) - tonumber(reserved))
redis.call('HDEL', KEYS[2], ARGV[1])
return 1
"""


class BudgetStoreUnavailable(Exception):
    """The application could not confirm a reservation."""


async def _redis() -> Redis | None:
    url = get_settings().redis_url
    if not url:
        return None
    return Redis.from_url(
        url,
        socket_connect_timeout=1.0,
        socket_timeout=1.0,
        retry=Retry(NoBackoff(), 0),
    )


class BudgetReservation:
    def __init__(self, key: str, identity: str, amount: float):
        self.key, self.identity, self.amount = key, identity, amount

    @classmethod
    async def reserve(cls, amount: float) -> BudgetReservation | None:
        if amount <= 0:
            raise ValueError("Reservation must be positive")
        key = f"ai-budget:{datetime.now(UTC):%Y-%m}"
        identity = uuid.uuid4().hex
        redis = await _redis()
        if redis is None:
            raise BudgetStoreUnavailable
        try:
            accepted = await redis.eval(
                _RESERVE,
                2,
                key,
                key + ":reservations",
                identity,
                amount,
                get_settings().openrouter_monthly_cutoff_usd,
            )
            return cls(key, identity, amount) if accepted else None
        except RedisError as exc:
            logger.warning("budget.reservation_failed", error_type=type(exc).__name__)
            raise BudgetStoreUnavailable from exc
        finally:
            await redis.aclose()

    async def settle(self, reported_cost: float | None) -> None:
        # Unknown/timeouts remain charged, even if the HTTP request outlives its task.
        if reported_cost is None or reported_cost < 0:
            return
        redis = await _redis()
        if redis is None:
            return
        try:
            await redis.eval(
                _SETTLE, 2, self.key, self.key + ":reservations", self.identity, reported_cost
            )
        except RedisError as exc:
            logger.warning("budget.settlement_failed", error_type=type(exc).__name__)
        finally:
            await redis.aclose()
