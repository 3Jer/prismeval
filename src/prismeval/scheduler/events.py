from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from redis.asyncio import Redis
from redis.asyncio.client import PubSub
from redis.exceptions import RedisError

from prismeval.db.enums import EvalRunStatus, TrialStatus

from .store import RunProgress

type EventType = Literal["snapshot", "trial_updated", "run_updated", "done"]
logger = logging.getLogger(__name__)


class TrialEventPayload(BaseModel):
    trial_id: UUID
    case_id: UUID
    sample_index: int
    status: TrialStatus
    attempt: int
    lease_owner: str | None = None
    error_type: str | None = None
    duration_ms: int | None = None


class RunEvent(BaseModel):
    event_type: EventType
    run_id: UUID
    timestamp: datetime
    run_status: EvalRunStatus
    total_trials: int
    counts: dict[str, int]
    trial: TrialEventPayload | None = None

    @classmethod
    def from_progress(
        cls,
        event_type: EventType,
        progress: RunProgress,
        trial: TrialEventPayload | None = None,
    ) -> RunEvent:
        return cls(
            event_type=event_type,
            run_id=progress.run_id,
            timestamp=datetime.now(timezone.utc),  # noqa: UP017
            run_status=progress.status,
            total_trials=progress.total_trials,
            counts={status.value: count for status, count in progress.counts.items()},
            trial=trial,
        )


class RunEventBus:
    def __init__(self, redis: Redis, key_prefix: str = "prismeval") -> None:
        self._redis = redis
        self._key_prefix = key_prefix

    def _run_channel(self, run_id: UUID) -> str:
        return f"{self._key_prefix}:runs:{run_id}:events"

    def _cancel_channel(self) -> str:
        return f"{self._key_prefix}:control:cancel"

    async def publish_run_event(self, event: RunEvent) -> None:
        await self._redis.publish(self._run_channel(event.run_id), event.model_dump_json())

    async def publish_cancel_signal(self, run_id: UUID) -> None:
        await self._redis.publish(self._cancel_channel(), str(run_id))

    async def publish_cancellation(self, progress: RunProgress) -> None:
        # The Run is already committed. Heartbeats and SSE snapshots can recover missed signals.
        try:
            await self.publish_run_event(RunEvent.from_progress("run_updated", progress))
        except (RedisError, OSError):
            logger.exception(
                "Failed to publish Run cancellation", extra={"run_id": str(progress.run_id)}
            )
        try:
            await self.publish_cancel_signal(progress.run_id)
        except (RedisError, OSError):
            logger.exception("Failed to signal Workers", extra={"run_id": str(progress.run_id)})

    @asynccontextmanager
    async def _subscribe(self, channel: str) -> AsyncIterator[PubSub]:
        async with self._redis.pubsub() as pubsub:
            await pubsub.subscribe(channel)
            # Sending SUBSCRIBE is not sufficient to know Redis registered the listener.
            ack = await pubsub.get_message(ignore_subscribe_messages=False, timeout=5)
            if ack is None or ack["type"] != "subscribe":
                raise TimeoutError(f"Redis did not acknowledge subscription to {channel}")
            yield pubsub

    def subscribe_run_events(self, run_id: UUID) -> AbstractAsyncContextManager[PubSub]:
        return self._subscribe(self._run_channel(run_id))

    def subscribe_cancel_signals(self) -> AbstractAsyncContextManager[PubSub]:
        return self._subscribe(self._cancel_channel())


def format_sse(event: RunEvent) -> str:
    return f"event: {event.event_type}\ndata: {event.model_dump_json()}\n\n"
