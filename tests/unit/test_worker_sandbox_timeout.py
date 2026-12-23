from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest

from prismeval.config import Settings
from prismeval.db.enums import RunnerType
from prismeval.errors import RateLimitExceededError
from prismeval.runner.base import RunnerResult, TrialExecutionRequest
from prismeval.runner.registry import RunnerRegistry
from prismeval.scheduler.events import RunEventBus
from prismeval.scheduler.rate_limiter import RedisRateLimiter
from prismeval.scheduler.store import ClaimedTrial, SchedulerStore
from prismeval.scheduler.worker import WorkerPool, _Execution
from prismeval.storage.base import ArtifactStore
from prismeval.storage.local import LocalArtifactStore


def _make_claimed(
    *,
    timeout_seconds: int = 1,
    agent_config: dict[str, Any] | None = None,
) -> ClaimedTrial:
    trial_id = uuid4()
    run_id = uuid4()
    return ClaimedTrial(
        trial_id=trial_id,
        run_id=run_id,
        case_id=uuid4(),
        case_external_id="case-1",
        case_title="Case 1",
        case_prompt="Solve the task",
        case_input_payload={},
        case_grader_config={},
        sample_index=0,
        attempt=1,
        max_attempts=3,
        lease_owner="worker-test",
        lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
        artifact_prefix=f"runs/{run_id}/trials/{trial_id}",
        runner_type=RunnerType.MOCK,
        agent_name="mock",
        agent_version="v1",
        agent_config=agent_config or {},
        timeout_seconds=timeout_seconds,
        run_started_transition=False,
    )


def _make_pool(
    runner: Any,
    tmp_path: Path,
    *,
    worker_concurrency: int = 2,
    sandbox_concurrency: int = 1,
    rate_limiter: Any | None = None,
) -> WorkerPool:
    settings = Settings(
        worker_concurrency=worker_concurrency,
        sandbox_concurrency=sandbox_concurrency,
    )
    registry = RunnerRegistry()
    registry.register("mock", runner)
    return WorkerPool(
        settings=settings,
        store=cast(SchedulerStore, object()),
        runner_lookup=registry,
        artifact_store=LocalArtifactStore(tmp_path),
        event_bus=cast(RunEventBus, object()),
        rate_limiter=cast(RedisRateLimiter | None, rate_limiter),
        enable_reaper=False,
    )


class _TimedSandboxRunner:
    requires_sandbox = True

    def __init__(self, delays: dict[str, float]) -> None:
        self._delays = delays
        self.active = 0
        self.max_active = 0
        self.cleaned: list[str] = []

    async def run(
        self, request: TrialExecutionRequest, artifact_store: ArtifactStore
    ) -> RunnerResult:
        del artifact_store
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            delay = self._delays[str(request.trial_id)]
            await asyncio.sleep(delay)
            return RunnerResult(exit_code=0, duration_ms=int(delay * 1000))
        finally:
            self.active -= 1

    async def cleanup(
        self, trial_id: Any, artifact_prefix: str, *, attempt: int | None = None
    ) -> None:
        del artifact_prefix, attempt
        self.cleaned.append(str(trial_id))


async def test_sandbox_queue_wait_does_not_consume_execution_timeout(tmp_path: Path) -> None:
    first = _make_claimed(timeout_seconds=1)
    second = _make_claimed(timeout_seconds=1)
    # First trial holds the single sandbox slot for 0.7s; second queues for 0.7s
    # then runs for 0.6s (1.3s wall time > 1s timeout, but only 0.6s execution time).
    runner = _TimedSandboxRunner({str(first.trial_id): 0.7, str(second.trial_id): 0.6})
    pool = _make_pool(runner, tmp_path, worker_concurrency=2, sandbox_concurrency=1)

    first_state = _Execution(first)
    second_state = _Execution(second)

    first_task = asyncio.create_task(pool._execute(first_state))
    await asyncio.sleep(0.05)
    second_task = asyncio.create_task(pool._execute(second_state))

    first_result, second_result = await asyncio.gather(first_task, second_task)
    assert first_result.exit_code == 0
    assert second_result.exit_code == 0
    assert runner.max_active == 1


async def test_execution_timeout_still_enforced_after_acquiring_sandbox(tmp_path: Path) -> None:
    slow = _make_claimed(timeout_seconds=1)
    quick = _make_claimed(timeout_seconds=1)
    runner = _TimedSandboxRunner({str(slow.trial_id): 5.0, str(quick.trial_id): 0.05})
    pool = _make_pool(runner, tmp_path, worker_concurrency=2, sandbox_concurrency=1)

    with pytest.raises(TimeoutError):
        await pool._execute(_Execution(slow))

    # Sandbox slot must be released after timeout so the next trial runs cleanly.
    result = await pool._execute(_Execution(quick))
    assert result.exit_code == 0
    assert runner.max_active == 1


async def test_rate_limiter_runs_after_sandbox_and_propagates_retryable_error(
    tmp_path: Path,
) -> None:
    events: list[str] = []

    class _RateLimiter:
        async def acquire(
            self,
            bucket_key: str,
            *,
            tokens: int,
            max_wait_seconds: float | None = None,
        ) -> None:
            del bucket_key, tokens, max_wait_seconds
            events.append("rate_limit_acquire")
            raise RateLimitExceededError("bucket exhausted")

    class _RecordingRunner(_TimedSandboxRunner):
        async def run(
            self, request: TrialExecutionRequest, artifact_store: ArtifactStore
        ) -> RunnerResult:
            events.append("runner_run")
            return await super().run(request, artifact_store)

    claimed = _make_claimed(timeout_seconds=1)
    runner = _RecordingRunner({str(claimed.trial_id): 0.05})
    pool = _make_pool(
        runner,
        tmp_path,
        worker_concurrency=1,
        sandbox_concurrency=1,
        rate_limiter=_RateLimiter(),
    )
    state = _Execution(claimed)

    with pytest.raises(RateLimitExceededError):
        await pool._execute(state)

    assert events == ["rate_limit_acquire"]
    assert state.runner is None
    assert not pool._sandbox.locked()


async def test_interrupt_cancels_sandbox_queue_wait_without_running_cleanup(
    tmp_path: Path,
) -> None:
    holder = _make_claimed(timeout_seconds=5)
    queued = _make_claimed(timeout_seconds=5)
    started = asyncio.Event()
    release = asyncio.Event()

    class _GateRunner:
        requires_sandbox = True

        def __init__(self) -> None:
            self.cleaned: list[str] = []

        async def run(
            self, request: TrialExecutionRequest, artifact_store: ArtifactStore
        ) -> RunnerResult:
            del request, artifact_store
            started.set()
            await release.wait()
            return RunnerResult(exit_code=0, duration_ms=10)

        async def cleanup(
            self, trial_id: Any, artifact_prefix: str, *, attempt: int | None = None
        ) -> None:
            del artifact_prefix, attempt
            self.cleaned.append(str(trial_id))

    runner = _GateRunner()
    pool = _make_pool(runner, tmp_path, worker_concurrency=2, sandbox_concurrency=1)
    holder_state = _Execution(holder)
    queued_state = _Execution(queued)

    holder_task = asyncio.create_task(holder_state.perform(pool._execute(holder_state)))
    await started.wait()
    queued_task = asyncio.create_task(queued_state.perform(pool._execute(queued_state)))
    await asyncio.sleep(0.05)

    queued_state.interrupt()
    with pytest.raises(asyncio.CancelledError):
        await queued_task

    assert queued_state.runner is None
    await pool._cleanup(queued_state)
    assert runner.cleaned == []

    release.set()
    assert (await holder_task).exit_code == 0


async def test_timeout_persists_partial_trace_metrics_and_duration(tmp_path: Path) -> None:
    from decimal import Decimal
    from types import SimpleNamespace

    from prismeval.db.enums import EvalRunStatus, TrialStatus
    from prismeval.scheduler.store import RunProgress, TransitionResult, TrialMetrics
    from prismeval.tracer.schema import TraceIngestRequest, TraceIngestResult

    transitions: list[dict[str, Any]] = []

    class _RecordingStore:
        async def transition_trial(
            self,
            trial_id: Any,
            *,
            worker_id: str,
            attempt: int,
            from_status: TrialStatus,
            to_status: TrialStatus,
            lease_seconds: float | None = None,
            metrics: TrialMetrics | None = None,
            error_type: str | None = None,
            error_message: str | None = None,
        ) -> TransitionResult:
            del worker_id, lease_seconds
            transitions.append(
                {
                    "from_status": from_status,
                    "to_status": to_status,
                    "metrics": metrics,
                    "error_type": error_type,
                    "error_message": error_message,
                }
            )
            now = datetime.now(UTC)
            trial = SimpleNamespace(
                id=trial_id,
                case_id=uuid4(),
                sample_index=0,
                status=to_status,
                attempt=attempt,
                lease_owner=None,
                error_type=error_type,
                duration_ms=metrics.duration_ms if metrics else None,
            )
            progress = RunProgress(
                run_id=uuid4(),
                status=EvalRunStatus.COMPLETED,
                total_trials=1,
                counts={to_status: 1},
                started_at=now,
                completed_at=now,
                updated_at=now,
            )
            return TransitionResult(
                trial=cast(Any, trial), progress=progress, run_status_changed=False
            )

    class _NoopBus:
        async def publish_run_event(self, event: Any) -> None:
            del event

    class _PartialTraceIngestor:
        def __init__(self, result: TraceIngestResult | None) -> None:
            self.requests: list[TraceIngestRequest] = []
            self._result = result

        async def ingest(self, request: TraceIngestRequest) -> TraceIngestResult:
            self.requests.append(request)
            if self._result is None:
                raise RuntimeError("trace unavailable")
            return self._result

    claimed = _make_claimed(timeout_seconds=10)
    ingested = TraceIngestResult(
        trial_id=claimed.trial_id,
        trace_id="a" * 32,
        attempt=1,
        source="events",
        span_count=5,
        payload_count=4,
        duration_ms=304212,
        exit_code=1,
        input_tokens=1200,
        output_tokens=300,
        cache_read_tokens=800,
        cost_usd=Decimal("0.0042"),
        turn_count=5,
    )
    ingestor = _PartialTraceIngestor(ingested)
    pool = WorkerPool(
        settings=Settings(worker_concurrency=1, sandbox_concurrency=1),
        store=cast(SchedulerStore, _RecordingStore()),
        runner_lookup=RunnerRegistry(),
        artifact_store=LocalArtifactStore(tmp_path),
        event_bus=cast(RunEventBus, _NoopBus()),
        trace_ingestor=ingestor,
        enable_reaper=False,
    )

    state = _Execution(claimed)
    state.execution_started_at = 0.0
    await pool._finish_error(state, TimeoutError())
    assert len(ingestor.requests) == 1
    assert ingestor.requests[0].duration_ms is not None and ingestor.requests[0].duration_ms >= 0
    assert transitions[-1]["to_status"] == TrialStatus.TIMEOUT
    assert transitions[-1]["error_type"] == "ExecutionTimeout"
    assert transitions[-1]["metrics"] == TrialMetrics(
        exit_code=1,
        duration_ms=304212,
        input_tokens=1200,
        output_tokens=300,
        cache_read_tokens=800,
        cost_usd=Decimal("0.0042"),
        turn_count=5,
    )

    # Fallback to wall-clock elapsed_ms when trace ingestion fails.
    pool._trace_ingestor = _PartialTraceIngestor(None)
    state_fallback = _Execution(claimed)
    state_fallback.execution_started_at = 0.0
    await pool._finish_error(state_fallback, TimeoutError())
    assert transitions[-1]["to_status"] == TrialStatus.TIMEOUT
    assert transitions[-1]["metrics"] is not None
    assert transitions[-1]["metrics"].duration_ms is not None
    assert transitions[-1]["metrics"].duration_ms > 0

    # Grading timeout must not overwrite already-persisted execution metrics.
    state_grading = _Execution(claimed, status=TrialStatus.GRADING)
    await pool._finish_error(state_grading, TimeoutError())
    assert transitions[-1]["to_status"] == TrialStatus.FAILED
    assert transitions[-1]["error_type"] == "GradingTimeout"
    assert transitions[-1]["metrics"] is None
