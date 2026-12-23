from __future__ import annotations

import asyncio
import logging
import os
import socket
from collections.abc import Coroutine
from contextlib import suppress
from dataclasses import dataclass, field
from time import monotonic
from typing import Any
from uuid import UUID, uuid4

from prismeval.config import Settings
from prismeval.db.enums import EvalRunStatus, TrialStatus
from prismeval.errors import (
    ExecutionTimeoutError,
    FatalExecutionError,
    LeaseLostError,
    RateLimitExceededError,
    RetryableExecutionError,
)
from prismeval.grader.base import GraderPipeline, NoopGraderPipeline
from prismeval.runner.base import AgentRunner, RunnerLookup, RunnerResult, TrialExecutionRequest
from prismeval.storage.base import ArtifactStore
from prismeval.tracer import (
    NoopTraceIngestor,
    TraceIngestor,
    TraceIngestRequest,
    TraceIngestResult,
)

from .events import RunEvent, RunEventBus, TrialEventPayload
from .fsm import ACTIVE_TRIAL_STATUSES, resolve_retry_or_fail
from .rate_limiter import RedisRateLimiter
from .reaper import LeaseReaper
from .store import ClaimedTrial, ReclaimedTrial, SchedulerStore, TrialMetrics

logger = logging.getLogger(__name__)


@dataclass(eq=False, slots=True)
class _Execution:
    claimed: ClaimedTrial
    status: TrialStatus = TrialStatus.RUNNING
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    operation: asyncio.Task[Any] | None = None
    runner: AgentRunner | None = None
    execution_started_at: float | None = None
    lease_lost: bool = False
    run_cancelled: bool = False

    @property
    def log_context(self) -> dict[str, str | int]:
        return {
            "run_id": str(self.claimed.run_id),
            "trial_id": str(self.claimed.trial_id),
            "worker_id": self.claimed.lease_owner,
            "attempt": self.claimed.attempt,
        }

    def interrupt(self, *, lease_lost: bool = False) -> None:
        if lease_lost:
            self.lease_lost = True
        else:
            self.run_cancelled = True
        if self.operation is not None:
            self.operation.cancel()

    def check_active(self) -> None:
        if self.lease_lost:
            raise LeaseLostError("Trial lease was lost")
        if self.run_cancelled:
            raise asyncio.CancelledError

    async def perform[T](self, operation: Coroutine[Any, Any, T]) -> T:
        # Cancel the active operation on a control message.
        # Database transitions continue under the per-Trial lock.
        self.operation = asyncio.create_task(operation)
        if self.lease_lost or self.run_cancelled:
            self.operation.cancel()
        try:
            return await self.operation
        finally:
            self.operation = None


class WorkerPool:
    def __init__(
        self,
        settings: Settings,
        store: SchedulerStore,
        runner_lookup: RunnerLookup,
        artifact_store: ArtifactStore,
        event_bus: RunEventBus,
        rate_limiter: RedisRateLimiter | None = None,
        grader_pipeline: GraderPipeline | None = None,
        worker_id: str | None = None,
        enable_reaper: bool = True,
        trace_ingestor: TraceIngestor | None = None,
    ) -> None:
        self._settings = settings
        self._store = store
        self._runner_lookup = runner_lookup
        self._artifact_store = artifact_store
        self._event_bus = event_bus
        self._rate_limiter = rate_limiter
        self._grader = grader_pipeline if grader_pipeline is not None else NoopGraderPipeline()
        self._trace_ingestor = trace_ingestor if trace_ingestor is not None else NoopTraceIngestor()
        self.worker_id = (
            worker_id
            if worker_id is not None
            else (f"{socket.gethostname()}-{os.getpid()}-{uuid4().hex[:8]}")
        )
        self._sandbox = asyncio.Semaphore(settings.sandbox_concurrency)
        self._inflight_by_run: dict[UUID, set[_Execution]] = {}
        self._reaper = (
            LeaseReaper(
                store,
                event_bus,
                settings.reaper_interval_seconds,
                on_reclaim=self._cleanup_reclaimed,
            )
            if enable_reaper
            else None
        )

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        async with asyncio.TaskGroup() as background:
            listener = background.create_task(self._listen_for_cancellations(stop_event))
            if self._reaper is not None:
                background.create_task(self._reaper.run_forever(stop_event))
            try:
                async with asyncio.TaskGroup() as workers:
                    for _ in range(self._settings.worker_concurrency):
                        workers.create_task(self._worker_loop(stop_event))
            finally:
                listener.cancel()

    async def _worker_loop(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                claimed = await self._store.claim_next_trial(
                    self.worker_id, self._settings.lease_seconds
                )
                if claimed is not None:
                    await self._process(claimed)
                    continue
            except Exception:
                logger.exception("Worker loop failed", extra={"worker_id": self.worker_id})
            with suppress(TimeoutError):
                await asyncio.wait_for(
                    stop_event.wait(), self._settings.worker_poll_interval_seconds
                )

    async def _listen_for_cancellations(self, stop_event: asyncio.Event) -> None:
        while True:
            try:
                async with self._event_bus.subscribe_cancel_signals() as subscriber:
                    while True:
                        message = await subscriber.get_message(
                            ignore_subscribe_messages=True, timeout=1
                        )
                        if message is None:
                            continue
                        data = message["data"]
                        try:
                            run_id = UUID(data.decode() if isinstance(data, bytes) else data)
                        except (TypeError, ValueError):
                            logger.warning("Ignoring malformed Run cancellation signal")
                            continue
                        for state in self._inflight_by_run.get(run_id, ()):
                            state.interrupt()
            except Exception:
                logger.exception(
                    "Worker cancellation listener failed", extra={"worker_id": self.worker_id}
                )
                if stop_event.is_set():
                    return
                await asyncio.sleep(self._settings.worker_poll_interval_seconds)

    async def _heartbeat(self, state: _Execution) -> None:
        claimed = state.claimed
        while True:
            await asyncio.sleep(self._settings.heartbeat_interval_seconds)
            async with state.lock:
                if state.status not in ACTIVE_TRIAL_STATUSES:
                    return
                try:
                    result = await self._store.heartbeat(
                        claimed.trial_id,
                        worker_id=self.worker_id,
                        attempt=claimed.attempt,
                        expected_status=state.status,
                        lease_seconds=self._settings.lease_seconds,
                    )
                except LeaseLostError:
                    logger.warning("Lost trial lease", extra=state.log_context)
                    state.interrupt(lease_lost=True)
                    return
                except Exception:
                    logger.exception("Trial heartbeat failed", extra=state.log_context)
                    continue
                if result.run_cancelled and not state.run_cancelled:
                    state.interrupt()

    async def _process(self, claimed: ClaimedTrial) -> None:
        state = _Execution(claimed)
        inflight = self._inflight_by_run.setdefault(claimed.run_id, set())
        inflight.add(state)
        heartbeat = asyncio.create_task(self._heartbeat(state))
        logger.info("Claimed trial", extra=state.log_context)
        try:
            try:
                progress = await self._store.get_run_progress(claimed.run_id)
                await self._publish(
                    state,
                    RunEvent.from_progress(
                        "trial_updated",
                        progress,
                        TrialEventPayload(
                            trial_id=claimed.trial_id,
                            case_id=claimed.case_id,
                            sample_index=claimed.sample_index,
                            status=TrialStatus.RUNNING,
                            attempt=claimed.attempt,
                            lease_owner=self.worker_id,
                        ),
                    ),
                )
                if claimed.run_started_transition:
                    await self._publish(state, RunEvent.from_progress("run_updated", progress))
                if progress.status == EvalRunStatus.CANCELLED:
                    state.interrupt()
                state.check_active()

                result = await state.perform(self._execute(state))
                state.check_active()
                await self._transition(
                    state,
                    TrialStatus.GRADING,
                    metrics=TrialMetrics(
                        exit_code=result.exit_code,
                        duration_ms=result.duration_ms,
                        input_tokens=result.input_tokens,
                        output_tokens=result.output_tokens,
                        cache_read_tokens=result.cache_read_tokens,
                        cost_usd=result.cost_usd,
                        turn_count=result.turn_count,
                    ),
                )
                state.check_active()
                await state.perform(self._ingest_trace(claimed, state.status, result=result))
                state.check_active()
                await state.perform(self._grade(claimed))
                state.check_active()
                await self._transition(state, TrialStatus.SUCCEEDED)
                if state.status == TrialStatus.CANCELLED:
                    await self._cleanup(state)
            except LeaseLostError:
                await self._cleanup(state)
                logger.warning("Stopped after losing trial lease", extra=state.log_context)
            except Exception as exc:
                await self._finish_error(state, exc)
        except asyncio.CancelledError:
            await self._cleanup(state)
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise
            try:
                if state.lease_lost or state.run_cancelled:
                    await self._finish_cancelled(state)
                else:
                    await self._transition(state, TrialStatus.FAILED, error_type="CancelledError")
            except LeaseLostError:
                logger.warning("Trial outcome rejected by lease fencing", extra=state.log_context)
            except Exception:
                logger.exception("Failed to persist trial outcome", extra=state.log_context)
        except LeaseLostError:
            logger.warning("Trial outcome rejected by lease fencing", extra=state.log_context)
        except Exception:
            logger.exception("Failed to persist trial outcome", extra=state.log_context)
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
            inflight.discard(state)
            if not inflight:
                self._inflight_by_run.pop(claimed.run_id)

    async def _execute(self, state: _Execution) -> RunnerResult:
        claimed = state.claimed
        runner = self._runner_lookup.get(claimed.runner_type.value)
        request = TrialExecutionRequest(
            run_id=claimed.run_id,
            trial_id=claimed.trial_id,
            case_id=claimed.case_id,
            case_external_id=claimed.case_external_id,
            sample_index=claimed.sample_index,
            attempt=claimed.attempt,
            prompt=claimed.case_prompt,
            input_payload=claimed.case_input_payload,
            agent_name=claimed.agent_name,
            agent_version=claimed.agent_version,
            agent_config=claimed.agent_config,
            artifact_prefix=claimed.artifact_prefix,
            timeout_seconds=claimed.timeout_seconds,
        )

        async def run_with_timeout() -> RunnerResult:
            if self._rate_limiter is not None:
                await self._rate_limiter.acquire(
                    str(claimed.agent_config.get("rate_limit_key", "global")),
                    tokens=int(claimed.agent_config.get("estimated_tokens", 100)),
                    max_wait_seconds=claimed.timeout_seconds,
                )
            state.runner = runner
            state.execution_started_at = monotonic()
            async with asyncio.timeout(claimed.timeout_seconds):
                return await runner.run(request, self._artifact_store)

        if runner.requires_sandbox or claimed.agent_config.get("use_sandbox"):
            async with self._sandbox:
                return await run_with_timeout()
        return await run_with_timeout()

    async def _grade(self, claimed: ClaimedTrial) -> None:
        async with asyncio.timeout(claimed.timeout_seconds):
            await self._grader.grade(
                claimed.trial_id,
                claimed.artifact_prefix,
                claimed.case_grader_config,
                attempt=claimed.attempt,
                lease_owner=self.worker_id,
                expected_status=TrialStatus.GRADING,
            )

    async def _finish_error(self, state: _Execution, error: Exception) -> None:
        if state.lease_lost or state.run_cancelled:
            await self._cleanup(state)
            await self._finish_cancelled(state)
            return

        error_type = type(error).__name__
        error_message = str(error)
        timed_out = isinstance(error, (TimeoutError, ExecutionTimeoutError))
        retryable = isinstance(error, (RetryableExecutionError, RateLimitExceededError))
        if timed_out:
            running = state.status == TrialStatus.RUNNING
            target = TrialStatus.TIMEOUT if running else TrialStatus.FAILED
            error_type = "ExecutionTimeout" if running else "GradingTimeout"
            error_message = None
        elif retryable:
            target = resolve_retry_or_fail(
                state.status, attempt=state.claimed.attempt, max_attempts=state.claimed.max_attempts
            )
        else:
            target = TrialStatus.FAILED
            logger.exception("Trial execution failed", extra=state.log_context)

        elapsed_ms = (
            int((monotonic() - state.execution_started_at) * 1000)
            if state.status == TrialStatus.RUNNING and state.execution_started_at is not None
            else None
        )
        ingested: TraceIngestResult | None = None
        try:
            if (
                state.status == TrialStatus.RUNNING
                and target in (TrialStatus.TIMEOUT, TrialStatus.FAILED)
                and (timed_out or retryable or isinstance(error, FatalExecutionError))
            ):
                ingested = await self._ingest_trace_best_effort(
                    state, error, duration_ms=elapsed_ms
                )
        finally:
            await self._cleanup(state)
        state.check_active()
        metrics: TrialMetrics | None = None
        if state.status == TrialStatus.RUNNING and target in (
            TrialStatus.TIMEOUT,
            TrialStatus.FAILED,
        ):
            if ingested is not None and ingested.span_count > 0:
                metrics = TrialMetrics(
                    exit_code=ingested.exit_code,
                    duration_ms=(
                        ingested.duration_ms if ingested.duration_ms is not None else elapsed_ms
                    ),
                    input_tokens=ingested.input_tokens,
                    output_tokens=ingested.output_tokens,
                    cache_read_tokens=ingested.cache_read_tokens,
                    cost_usd=ingested.cost_usd,
                    turn_count=ingested.turn_count,
                )
            elif elapsed_ms is not None:
                metrics = TrialMetrics(duration_ms=elapsed_ms)
        await self._transition(
            state,
            target,
            metrics=metrics,
            error_type=error_type,
            error_message=error_message,
        )

    async def _ingest_trace(
        self,
        claimed: ClaimedTrial,
        status: TrialStatus,
        *,
        result: RunnerResult | None = None,
        error: Exception | None = None,
        duration_ms: int | None = None,
    ) -> TraceIngestResult:
        metrics = result.model_dump(exclude={"output_summary", "metadata"}) if result else {}
        if result is None and duration_ms is not None:
            metrics["duration_ms"] = duration_ms
        return await self._trace_ingestor.ingest(
            TraceIngestRequest(
                trial_id=claimed.trial_id,
                run_id=claimed.run_id,
                attempt=claimed.attempt,
                artifact_prefix=claimed.artifact_prefix,
                runner_type=claimed.runner_type,
                agent_name=claimed.agent_name,
                agent_version=claimed.agent_version,
                prompt=claimed.case_prompt,
                lease_owner=self.worker_id,
                expected_status=status,
                error_type=type(error).__name__ if error is not None else None,
                error_message=str(error) if error is not None else None,
                **metrics,
            )
        )

    async def _ingest_trace_best_effort(
        self, state: _Execution, error: Exception, *, duration_ms: int | None = None
    ) -> TraceIngestResult | None:
        try:
            async with asyncio.timeout(min(10, state.claimed.timeout_seconds)):
                return await state.perform(
                    self._ingest_trace(
                        state.claimed, state.status, error=error, duration_ms=duration_ms
                    )
                )
        except LeaseLostError:
            raise
        except Exception:
            logger.warning(
                "Could not persist partial Trial trace", exc_info=True, extra=state.log_context
            )
            return None

    async def _transition(
        self,
        state: _Execution,
        target: TrialStatus,
        *,
        metrics: TrialMetrics | None = None,
        error_type: str | None = None,
        error_message: str | None = None,
    ) -> None:
        claimed = state.claimed
        async with state.lock:
            if state.lease_lost:
                raise LeaseLostError("Trial lease was lost")
            result = await self._store.transition_trial(
                claimed.trial_id,
                worker_id=self.worker_id,
                attempt=claimed.attempt,
                from_status=state.status,
                to_status=target,
                lease_seconds=self._settings.lease_seconds,
                metrics=metrics,
                error_type=error_type,
                error_message=error_message,
            )
            state.status = result.trial.status
            if (
                state.status == TrialStatus.GRADING
                and result.progress.status == EvalRunStatus.CANCELLED
            ):
                state.interrupt()
        trial = result.trial
        logger.info("Trial transitioned to %s", trial.status, extra=state.log_context)
        await self._publish(
            state,
            RunEvent.from_progress(
                "trial_updated",
                result.progress,
                TrialEventPayload(
                    trial_id=trial.id,
                    case_id=trial.case_id,
                    sample_index=trial.sample_index,
                    status=trial.status,
                    attempt=trial.attempt,
                    lease_owner=trial.lease_owner,
                    error_type=trial.error_type,
                    duration_ms=trial.duration_ms,
                ),
            ),
        )
        if result.run_status_changed:
            await self._publish(state, RunEvent.from_progress("run_updated", result.progress))

    async def _finish_cancelled(self, state: _Execution) -> None:
        if state.run_cancelled and not state.lease_lost and state.status in ACTIVE_TRIAL_STATUSES:
            await self._transition(state, TrialStatus.CANCELLED, error_type="RunCancelled")

    async def _publish(self, state: _Execution, event: RunEvent) -> None:
        try:
            await self._event_bus.publish_run_event(event)
        except Exception:
            logger.exception("Trial event publication failed", extra=state.log_context)

    async def _cleanup(self, state: _Execution) -> None:
        if state.runner is None:
            return
        try:
            async with asyncio.timeout(state.claimed.timeout_seconds):
                await state.runner.cleanup(
                    state.claimed.trial_id,
                    state.claimed.artifact_prefix,
                    attempt=state.claimed.attempt,
                )
        except Exception:
            logger.exception("Trial cleanup failed", extra=state.log_context)

    async def _cleanup_reclaimed(self, reclaimed: ReclaimedTrial) -> None:
        if reclaimed.runner_type is not None:
            runner = self._runner_lookup.get(reclaimed.runner_type.value)
            async with asyncio.timeout(self._settings.lease_seconds):
                await runner.cleanup(
                    reclaimed.trial_id, reclaimed.artifact_prefix, attempt=reclaimed.attempt
                )
