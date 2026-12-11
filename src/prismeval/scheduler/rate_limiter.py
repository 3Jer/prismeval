from __future__ import annotations

import asyncio
from dataclasses import dataclass
from importlib.resources import files

from redis.asyncio import Redis

from prismeval.errors import RateLimitExceededError, ValidationError


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    allowed: bool
    retry_after_ms: int
    rpm_remaining: int
    tpm_remaining: int


class RedisRateLimiter:
    def __init__(
        self,
        redis: Redis,
        *,
        rpm_limit: int,
        tpm_limit: int,
        key_prefix: str = "prismeval",
        bucket_ttl_seconds: int = 120,
    ) -> None:
        if min(rpm_limit, tpm_limit, bucket_ttl_seconds) <= 0:
            raise ValidationError("Rate limits and bucket TTL must be positive")
        self._rpm_limit = rpm_limit
        self._tpm_limit = tpm_limit
        self._key_prefix = key_prefix
        self._ttl = bucket_ttl_seconds
        script = files(__package__).joinpath("lua/token_bucket.lua").read_text(encoding="utf-8")
        self._script = redis.register_script(script)

    async def try_acquire(
        self,
        bucket_key: str = "global",
        *,
        tokens: int = 1,
        requests: int = 1,
        rpm_limit: int | None = None,
        tpm_limit: int | None = None,
    ) -> RateLimitDecision:
        rpm = self._rpm_limit if rpm_limit is None else rpm_limit
        tpm = self._tpm_limit if tpm_limit is None else tpm_limit
        if requests <= 0 or tokens < 0:
            raise ValidationError("Requests must be positive and tokens must be nonnegative")
        if rpm <= 0 or tpm <= 0:
            raise ValidationError("Rate limits must be positive")
        if requests > rpm or tokens > tpm:
            raise RateLimitExceededError(f"Request exceeds the capacity of bucket {bucket_key!r}")

        prefix = f"{self._key_prefix}:rate_limit:{bucket_key}"
        allowed, wait, rpm_remaining, tpm_remaining = await self._script(
            keys=[f"{prefix}:rpm", f"{prefix}:tpm"],
            args=[rpm, rpm / 60, tpm, tpm / 60, requests, tokens, self._ttl],
        )
        return RateLimitDecision(bool(allowed), wait, rpm_remaining, tpm_remaining)

    async def acquire(
        self,
        bucket_key: str = "global",
        *,
        tokens: int = 1,
        requests: int = 1,
        max_wait_seconds: float | None = None,
        rpm_limit: int | None = None,
        tpm_limit: int | None = None,
    ) -> RateLimitDecision:
        loop = asyncio.get_running_loop()
        deadline = None if max_wait_seconds is None else loop.time() + max_wait_seconds
        try:
            # A zero wait still permits one immediate acquisition attempt.
            async with asyncio.timeout_at(None if max_wait_seconds == 0 else deadline):
                while True:
                    decision = await self.try_acquire(
                        bucket_key,
                        tokens=tokens,
                        requests=requests,
                        rpm_limit=rpm_limit,
                        tpm_limit=tpm_limit,
                    )
                    if decision.allowed:
                        return decision
                    remaining = None if deadline is None else deadline - loop.time()
                    if remaining is not None and remaining <= 0:
                        break
                    delay = decision.retry_after_ms / 1000
                    await asyncio.sleep(delay if remaining is None else min(delay, remaining))
        except TimeoutError as exc:
            raise RateLimitExceededError(f"Timed out waiting for bucket {bucket_key!r}") from exc
        raise RateLimitExceededError(f"Timed out waiting for bucket {bucket_key!r}")
