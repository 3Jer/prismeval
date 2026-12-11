from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable

from .events import RunEvent, RunEventBus, TrialEventPayload
from .fsm import ACTIVE_TRIAL_STATUSES
from .store import ReclaimedTrial, SchedulerStore

logger = logging.getLogger(__name__)


class LeaseReaper:
    def __init__(
        self,
        store: SchedulerStore,
        event_bus: RunEventBus,
        interval_seconds: float,
        batch_size: int = 50,
        on_reclaim: Callable[[ReclaimedTrial], Awaitable[None]] | None = None,
    ) -> None:
        self._store = store
        self._event_bus = event_bus
        self._interval = interval_seconds
        self._batch_size = batch_size
        self._on_reclaim = on_reclaim

    async def run_once(self) -> list[ReclaimedTrial]:
        reclaimed = await self._store.reclaim_expired_leases(limit=self._batch_size)
        changed_runs = []
        for trial in reclaimed:
            extra = {
                "run_id": str(trial.run_id),
                "trial_id": str(trial.trial_id),
                "worker_id": trial.previous_lease_owner,
                "attempt": trial.attempt,
            }
            logger.info("Reclaimed trial as %s", trial.new_status, extra=extra)
            if trial.run_status_changed:
                changed_runs.append(trial.progress)
            payload = TrialEventPayload(
                trial_id=trial.trial_id,
                case_id=trial.case_id,
                sample_index=trial.sample_index,
                status=trial.new_status,
                attempt=trial.attempt,
                error_type=trial.error_type,
            )
            try:
                await self._event_bus.publish_run_event(
                    RunEvent.from_progress("trial_updated", trial.progress, payload)
                )
            except Exception:
                logger.exception("Reclaimed trial event publication failed", extra=extra)
        for progress in changed_runs:
            try:
                await self._event_bus.publish_run_event(
                    RunEvent.from_progress("run_updated", progress)
                )
            except Exception:
                logger.exception(
                    "Reclaimed Run event publication failed", extra={"run_id": str(progress.run_id)}
                )
        if self._on_reclaim is not None:
            for trial in reclaimed:
                if trial.previous_status in ACTIVE_TRIAL_STATUSES:
                    try:
                        await self._on_reclaim(trial)
                    except Exception:
                        logger.exception(
                            "Reclaimed trial cleanup failed",
                            extra={
                                "run_id": str(trial.run_id),
                                "trial_id": str(trial.trial_id),
                                "worker_id": trial.previous_lease_owner,
                                "attempt": trial.attempt,
                            },
                        )
        return reclaimed

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                await self.run_once()
            except Exception:
                logger.exception("Lease reaper failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), self._interval)
