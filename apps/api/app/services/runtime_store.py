"""Shared Redis rate windows, in addition to the local per-client limits."""

from __future__ import annotations

from app.core.config import get_settings


async def _redis():
    settings = get_settings()
    if not settings.redis_url:
        return None
    from redis.asyncio import Redis

    return Redis.from_url(settings.redis_url, socket_connect_timeout=0.2, socket_timeout=0.2)


async def enforce_redis_limits(client_hash: str) -> bool:
    """Return True when Redis is degraded; raise ValueError when a limit is hit."""
    try:
        redis = await _redis()
    except ValueError:
        # A malformed URL isn't a quota denial. Session admission still fails closed.
        return True
    if redis is None:
        return True
    settings = get_settings()
    minute_key = f"limit:minute:{client_hash}"
    day_key = f"limit:day:{client_hash}"
    try:
        async with redis.pipeline(transaction=True) as pipeline:
            pipeline.incr(minute_key)
            pipeline.expire(minute_key, 60, nx=True)
            pipeline.incr(day_key)
            pipeline.expire(day_key, 86_400, nx=True)
            minute_count, _, day_count, _ = await pipeline.execute()
        if minute_count > settings.public_chat_rate_limit_per_minute:
            raise ValueError("minute")
        if day_count > settings.public_chat_rate_limit_per_day:
            raise ValueError("day")
        return False
    except ValueError:
        raise
    except Exception:  # noqa: BLE001
        return True
    finally:
        await redis.aclose()
