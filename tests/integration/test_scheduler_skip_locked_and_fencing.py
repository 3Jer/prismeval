from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from prismeval.config import Settings
from prismeval.db.engine import create_session_factory
from prismeval.db.enums import EvalRunStatus, TrialStatus
from prismeval.db.models import EvalRun, Trial
from prismeval.db.types import db_clock_now
from prismeval.errors import LeaseLostError
from prismeval.grader.base import GradeSummary
from prismeval.runner.mock_runner import MockRunner
from prismeval.runner.registry import RunnerRegistry
from prismeval.scheduler.events import RunEventBus
from prismeval.scheduler.reaper import LeaseReaper
from prismeval.scheduler.store import ReclaimedTrial, SchedulerStore
from prismeval.scheduler.worker import WorkerPool
from prismeval.storage.local import LocalArtifactStore

pytestmark = pytest.mark.integration


type MakeRun = Callable[..., Awaitable[UUID]]


@pytest.fixture
def make_run(client: AsyncClient) -> MakeRun:
    async def create(*payloads: dict[str, Any], k: int = 1, timeout_seconds: int = 1) -> UUID:
        dataset_resp = await client.post(
            "/api/v1/datasets", json={"name": "scheduler", "version": "v1"}
        )
        assert dataset_resp.status_code == 201, dataset_resp.text
        dataset_id = dataset_resp.json()["id"]
        for index, payload in enumerate(payloads or ({},)):
            response = await client.post(
                f"/api/v1/datasets/{dataset_id}/cases",
                json={
                    "external_id": str(index),
                    "title": "Test",
                    "prompt": "Test",
                    "input_payload": payload,
                },
            )
            assert response.status_code == 201, response.text
        response = await client.post(
            "/api/v1/runs",
            json={
                "name": "scheduler",
                "dataset_id": dataset_id,
                "runner_type": "mock",
                "agent_name": "mock",
                "agent_version": "v1",
                "k": k,
                "timeout_seconds": timeout_seconds,
            },
        )
        assert response.status_code == 201, response.text
        return UUID(response.json()["id"])

    return create


@pytest.fixture
def store(engine: AsyncEngine) -> SchedulerStore:
    return SchedulerStore(create_session_factory(engine))


async def test_skip_locked_does_not_lock_parent_run(
    store: SchedulerStore, engine: AsyncEngine, make_run: MakeRun
) -> None:
    run_id = await make_run(k=20)
    first = await store.claim_next_trial("first", 60)
    assert first is not None and first.run_started_transition
    with pytest.raises(LeaseLostError):
        await store.heartbeat(
            first.trial_id,
            worker_id="FIRST",
            attempt=first.attempt,
            expected_status=TrialStatus.RUNNING,
            lease_seconds=60,
        )
    async with create_session_factory(engine).begin() as session:
        await session.execute(select(EvalRun.id).where(EvalRun.id == run_id).with_for_update())
        async with asyncio.timeout(5):
            batch = await asyncio.gather(*(store.claim_next_trial(str(i), 60) for i in range(8)))
    claims = [first, *batch]
    while claim := await store.claim_next_trial("drain", 60):
        claims.append(claim)
    assert len(claims) == 20
    assert all(claim is not None for claim in claims)
    assert len({claim.trial_id for claim in claims if claim is not None}) == 20


async def test_reaper_and_stale_attempt_fencing(
    store: SchedulerStore, make_run: MakeRun, redis_client: Redis, integration_settings: Settings
) -> None:
    run_id = await make_run()
    old = await store.claim_next_trial("worker", 0.05)
    assert old is not None
    await asyncio.sleep(0.10)
    with pytest.raises(LeaseLostError):
        await store.heartbeat(
            old.trial_id,
            worker_id="worker",
            attempt=1,
            expected_status=TrialStatus.RUNNING,
            lease_seconds=10,
        )
    with pytest.raises(LeaseLostError):
        await store.transition_trial(
            old.trial_id,
            worker_id="worker",
            attempt=1,
            from_status=TrialStatus.RUNNING,
            to_status=TrialStatus.GRADING,
        )
    bus = RunEventBus(redis_client, integration_settings.redis_key_prefix)
    cleaned = []

    async def cleanup(trial: ReclaimedTrial) -> None:
        cleaned.append(trial.trial_id)

    reaper = LeaseReaper(store, bus, 1, on_reclaim=cleanup)
    async with bus.subscribe_run_events(run_id) as subscription:
        [reclaimed] = await reaper.run_once()
        event = await subscription.get_message(ignore_subscribe_messages=True, timeout=1)
    assert event and event["type"] == "message"
    assert reclaimed.new_status == TrialStatus.PENDING
    assert cleaned == [old.trial_id]
    assert await reaper.run_once() == []

    # Reusing the worker ID still cannot bypass the attempt fencing.
    new = await store.claim_next_trial("worker", 10)
    assert new is not None and new.attempt == 2
    with pytest.raises(LeaseLostError):
        await store.heartbeat(
            old.trial_id,
            worker_id=old.lease_owner,
            attempt=old.attempt,
            expected_status=TrialStatus.RUNNING,
            lease_seconds=10,
        )
    with pytest.raises(LeaseLostError):
        await store.transition_trial(
            old.trial_id,
            worker_id=old.lease_owner,
            attempt=old.attempt,
            from_status=TrialStatus.RUNNING,
            to_status=TrialStatus.FAILED,
        )
    await store.transition_trial(
        new.trial_id,
        worker_id=new.lease_owner,
        attempt=new.attempt,
        from_status=TrialStatus.RUNNING,
        to_status=TrialStatus.GRADING,
    )
    result = await store.transition_trial(
        new.trial_id,
        worker_id=new.lease_owner,
        attempt=new.attempt,
        from_status=TrialStatus.GRADING,
        to_status=TrialStatus.SUCCEEDED,
    )
    assert result.progress.status == EvalRunStatus.COMPLETED
    assert result.run_status_changed
    assert result.trial.attempt == 2
    assert result.progress.counts[TrialStatus.SUCCEEDED] == 1


async def test_reaper_exhaustion(store: SchedulerStore, make_run: MakeRun) -> None:
    run_id = await make_run()
    for expected in (TrialStatus.PENDING, TrialStatus.PENDING, TrialStatus.FAILED):
        assert await store.claim_next_trial("crashed", 0.01) is not None
        await asyncio.sleep(0.03)
        [reclaimed] = await store.reclaim_expired_leases()
        assert reclaimed.new_status == expected
    assert reclaimed.error_type == "LeaseExpiredExhausted"
    assert (await store.get_run_progress(run_id)).status == EvalRunStatus.COMPLETED


async def test_heartbeat_rechecks_expiry_after_waiting_for_trial_lock(
    store: SchedulerStore,
    engine: AsyncEngine,
    make_run: MakeRun,
) -> None:
    await make_run()
    claim = await store.claim_next_trial("worker", 0.5)
    assert claim is not None
    sessions = create_session_factory(engine)
    async with (
        asyncio.timeout(4),
        engine.connect() as heartbeat_connection,
        asyncio.TaskGroup() as tasks,
        sessions.begin() as locker,
    ):
        heartbeat_id = await heartbeat_connection.scalar(text("SELECT CONNECTION_ID()"))
        await heartbeat_connection.commit()
        heartbeat_store = SchedulerStore(async_sessionmaker(heartbeat_connection))
        await locker.execute(select(Trial.id).where(Trial.id == claim.trial_id).with_for_update())
        locker_id = await locker.scalar(text("SELECT CONNECTION_ID()"))

        async def heartbeat() -> None:
            with pytest.raises(LeaseLostError):
                await heartbeat_store.heartbeat(
                    claim.trial_id,
                    worker_id="worker",
                    attempt=1,
                    expected_status=TrialStatus.RUNNING,
                    lease_seconds=30,
                )

        tasks.create_task(heartbeat())
        async with sessions() as observer:
            while not await observer.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM performance_schema.data_lock_waits w "
                    "JOIN performance_schema.threads b ON b.THREAD_ID = w.BLOCKING_THREAD_ID "
                    "JOIN performance_schema.threads r ON r.THREAD_ID = w.REQUESTING_THREAD_ID "
                    "WHERE b.PROCESSLIST_ID = :locker_id AND r.PROCESSLIST_ID = :heartbeat_id)"
                ),
                {"locker_id": locker_id, "heartbeat_id": heartbeat_id},
            ):
                await asyncio.sleep(0.01)
        while not await locker.scalar(select(db_clock_now() > claim.lease_expires_at)):
            await asyncio.sleep(0.01)


async def test_cancel_run_counts_all_batches(store: SchedulerStore, make_run: MakeRun) -> None:
    run_id = await make_run(k=1001)
    run, cancelled, progress = await store.cancel_run(run_id)
    assert run.status == EvalRunStatus.CANCELLED
    assert cancelled == progress.counts[TrialStatus.CANCELLED] == 1001
    assert await store.claim_next_trial("other", 60) is None


async def test_cancel_recovers_pending_trial_after_claim_transaction_rolls_back(
    store: SchedulerStore,
    engine: AsyncEngine,
    make_run: MakeRun,
) -> None:
    run_id = await make_run(k=2)
    async with create_session_factory(engine)() as session:
        locked = await session.scalar(
            select(Trial.id).where(Trial.run_id == run_id).limit(1).with_for_update()
        )
        async with asyncio.timeout(2):
            _, cancelled, progress = await store.cancel_run(run_id)
        assert cancelled == 1
        assert progress.counts[TrialStatus.PENDING] == 1
        await session.rollback()

    assert await store.claim_next_trial("other", 60) is None
    [reclaimed] = await store.reclaim_expired_leases()
    assert reclaimed.trial_id == locked
    assert reclaimed.new_status == TrialStatus.CANCELLED
    assert reclaimed.error_type == "RunCancelled"
    assert reclaimed.progress.counts[TrialStatus.CANCELLED] == 2


@pytest.mark.parametrize(
    ("mock", "grading_error", "expected", "attempts", "error_type"),
    [
        ({"fail_attempts": 2}, None, TrialStatus.SUCCEEDED, 3, None),
        ({"fatal_error": True}, None, TrialStatus.FAILED, 1, "FatalExecutionError"),
        ({"hang": True}, None, TrialStatus.TIMEOUT, 1, "ExecutionTimeout"),
        ({}, TimeoutError, TrialStatus.FAILED, 1, "GradingTimeout"),
        ({}, asyncio.CancelledError, TrialStatus.FAILED, 1, "CancelledError"),
    ],
)
async def test_worker_execution_outcomes(
    mock: dict[str, Any],
    grading_error: type[BaseException] | None,
    expected: TrialStatus,
    attempts: int,
    error_type: str | None,
    store: SchedulerStore,
    engine: AsyncEngine,
    make_run: MakeRun,
    redis_client: Redis,
    integration_settings: Settings,
    tmp_path: Path,
) -> None:
    class FailingGrader:
        def __init__(self, error: type[BaseException]) -> None:
            self._error = error

        async def grade(
            self,
            trial_id: UUID,
            artifact_prefix: str,
            grader_config: dict[str, Any],
            *,
            attempt: int | None = None,
            lease_owner: str | None = None,
            expected_status: TrialStatus | None = None,
        ) -> GradeSummary:
            raise self._error()

    run_id = await make_run({"mock": mock})
    settings = integration_settings.model_copy(update={"worker_poll_interval_seconds": 0.02})
    registry = RunnerRegistry()
    registry.register("mock", MockRunner())
    worker = WorkerPool(
        settings,
        store,
        registry,
        LocalArtifactStore(tmp_path),
        RunEventBus(redis_client, settings.redis_key_prefix),
        grader_pipeline=FailingGrader(grading_error) if grading_error is not None else None,
        enable_reaper=False,
    )
    stop = asyncio.Event()
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(worker.run_forever(stop))
        try:
            async with asyncio.timeout(10):
                while (await store.get_run_progress(run_id)).status != EvalRunStatus.COMPLETED:
                    await asyncio.sleep(0.02)
        finally:
            stop.set()
    async with create_session_factory(engine)() as session:
        trial = await session.scalar(select(Trial).where(Trial.run_id == run_id))
        assert trial is not None
        assert (trial.status, trial.attempt, trial.error_type) == (expected, attempts, error_type)
