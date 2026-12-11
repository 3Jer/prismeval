from __future__ import annotations

import asyncio

import pytest
from redis.asyncio import Redis

from prismeval.config import Settings
from prismeval.errors import RateLimitExceededError, ValidationError
from prismeval.scheduler.rate_limiter import RedisRateLimiter

pytestmark = pytest.mark.integration


async def test_rpm_limit_is_atomic(redis_client: Redis, integration_settings: Settings) -> None:
    limiter = RedisRateLimiter(
        redis_client, rpm_limit=4, tpm_limit=100, key_prefix=integration_settings.redis_key_prefix
    )
    decisions = await asyncio.gather(*(limiter.try_acquire(tokens=0) for _ in range(8)))
    assert sum(decision.allowed for decision in decisions) == 4
    assert all(decision.retry_after_ms > 0 for decision in decisions if not decision.allowed)


async def test_tpm_rejection_preserves_rpm(
    redis_client: Redis, integration_settings: Settings
) -> None:
    limiter = RedisRateLimiter(
        redis_client, rpm_limit=3, tpm_limit=60, key_prefix=integration_settings.redis_key_prefix
    )
    assert (await limiter.try_acquire(tokens=60)).allowed
    blocked = await limiter.try_acquire(tokens=40)
    assert not blocked.allowed
    assert blocked.retry_after_ms > 0
    assert blocked.rpm_remaining == 2
    assert (await limiter.try_acquire(tokens=0, requests=2)).allowed


async def test_acquire_refills_and_enforces_bounds(
    redis_client: Redis, integration_settings: Settings
) -> None:
    limiter = RedisRateLimiter(
        redis_client, rpm_limit=240, tpm_limit=240, key_prefix=integration_settings.redis_key_prefix
    )
    assert (await limiter.try_acquire(tokens=240)).allowed
    with pytest.raises(RateLimitExceededError):
        await limiter.acquire(tokens=4, max_wait_seconds=0.02)
    assert (await limiter.acquire(tokens=1, max_wait_seconds=1)).allowed
    with pytest.raises(RateLimitExceededError):
        await limiter.acquire(tokens=241)
    with pytest.raises(ValidationError):
        await limiter.try_acquire(requests=0)
