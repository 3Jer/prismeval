from __future__ import annotations

import asyncio
import os
import signal
import socket
import subprocess
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import uvicorn
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from prismeval.api.app import create_app
from prismeval.config import Settings
from prismeval.db.engine import create_session_factory
from prismeval.db.enums import EvalRunStatus, TrialStatus
from prismeval.db.models import Trial
from prismeval.scheduler.events import RunEvent
from prismeval.scheduler.store import SchedulerStore

pytestmark = pytest.mark.integration


@pytest.fixture
async def live_client(integration_settings: Settings) -> AsyncIterator[AsyncClient]:
    settings = integration_settings.model_copy(update={"sse_keepalive_seconds": 0.15})
    server = uvicorn.Server(
        uvicorn.Config(create_app(settings), log_level="warning", timeout_graceful_shutdown=2)
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Live API failed to start")
                    await asyncio.sleep(0.01)
            async with AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10) as client:
                yield client
        finally:
            server.should_exit = True
            await task


async def _create_run(client: AsyncClient, cases: int, k: int, delay_ms: int) -> UUID:
    response = await client.post("/api/v1/datasets", json={"name": "test", "version": "1"})
    assert response.status_code == 201, response.text
    dataset_id = response.json()["id"]
    for index in range(cases):
        case = await client.post(
            f"/api/v1/datasets/{dataset_id}/cases",
            json={"external_id": str(index), "title": "Test", "prompt": "Test"},
        )
        assert case.status_code == 201, case.text
    run = await client.post(
        "/api/v1/runs",
        json={
            "name": "Worker integration",
            "dataset_id": dataset_id,
            "runner_type": "mock",
            "agent_name": "mock",
            "agent_version": "v1",
            "k": k,
            "agent_config": {"mock": {"delay_ms": delay_ms}},
        },
    )
    assert run.status_code == 201, run.text
    return UUID(run.json()["id"])


@contextmanager
def _worker(settings: Settings, artifact_dir: Path, worker_id: str) -> Iterator[subprocess.Popen]:
    env = {
        **os.environ,
        "PRISMEVAL_DATABASE_URL": settings.database_url,
        "PRISMEVAL_REDIS_URL": settings.redis_url,
        "PRISMEVAL_REDIS_KEY_PREFIX": settings.redis_key_prefix,
        "PRISMEVAL_ARTIFACT_DIR": str(artifact_dir),
        "PRISMEVAL_LEASE_SECONDS": "2.0",
        "PRISMEVAL_HEARTBEAT_INTERVAL_SECONDS": "0.4",
        "PRISMEVAL_REAPER_INTERVAL_SECONDS": "0.4",
        "PRISMEVAL_WORKER_POLL_INTERVAL_SECONDS": "0.05",
        "PRISMEVAL_LLM_RPM_LIMIT": "1000",
        "PRISMEVAL_LLM_TPM_LIMIT": "100000",
        "UV_NO_SYNC": "1",
    }
    with (artifact_dir / f"{worker_id}.log").open("w+") as log:
        process = subprocess.Popen(
            ["uv", "run", "prismeval", "worker", "--worker-id", worker_id, "--concurrency", "4"],
            env=env,
            start_new_session=True,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            yield process
        except Exception:
            log.seek(0)
            print(log.read())
            raise
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGTERM)
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)
                    raise
                assert process.returncode == 0


async def _consume_events(
    client: AsyncClient, run_id: UUID, ready: asyncio.Event
) -> list[RunEvent]:
    events = []
    async with client.stream("GET", f"/api/v1/runs/{run_id}/events") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["x-accel-buffering"] == "no"
        async for line in response.aiter_lines():
            if line.startswith("data: "):
                event = RunEvent.model_validate_json(line[6:])
                events.append(event)
                if event.event_type == "snapshot":
                    ready.set()
    return events


async def _wait_for_trials(
    engine: AsyncEngine, run_id: UUID, predicate: Callable[[list[Trial]], bool]
) -> list[Trial]:
    factory = create_session_factory(engine)
    async with asyncio.timeout(20):
        while True:
            async with factory() as session:
                trials = list(await session.scalars(select(Trial).where(Trial.run_id == run_id)))
            if predicate(trials):
                return trials
            await asyncio.sleep(0.02)


async def test_kill9_resumes_only_unfinished_trials(
    live_client: AsyncClient,
    integration_settings: Settings,
    engine: AsyncEngine,
    tmp_path: Path,
    redis_client: Redis,
) -> None:
    run_id = await _create_run(live_client, cases=10, k=3, delay_ms=280)
    ready = asyncio.Event()
    async with asyncio.TaskGroup() as tasks:
        consumer = tasks.create_task(_consume_events(live_client, run_id, ready))
        async with asyncio.timeout(5):
            await ready.wait()
        with _worker(integration_settings, tmp_path, "first") as first:
            before = await _wait_for_trials(
                engine,
                run_id,
                lambda trials: (
                    sum(t.status == TrialStatus.SUCCEEDED for t in trials) >= 4
                    and any(t.status == TrialStatus.RUNNING for t in trials)
                ),
            )
            os.killpg(first.pid, signal.SIGKILL)
            assert await asyncio.to_thread(first.wait, 5) == -signal.SIGKILL

        with _worker(integration_settings, tmp_path, "second"):
            async with asyncio.timeout(20):
                events = await consumer
            after = await _wait_for_trials(
                engine,
                run_id,
                lambda trials: all(t.status == TrialStatus.SUCCEEDED for t in trials),
            )

    assert len(after) == 30
    by_id = {trial.id: trial for trial in after}
    for trial in before:
        if trial.status == TrialStatus.SUCCEEDED:
            assert trial.attempt == by_id[trial.id].attempt == 1
            assert trial.finished_at == by_id[trial.id].finished_at
    assert any(
        trial.status == TrialStatus.RUNNING and by_id[trial.id].attempt >= 2 for trial in before
    )
    assert events[0].event_type == "snapshot"
    assert events[-1].event_type == "done"
    assert events[-1].run_status == EvalRunStatus.COMPLETED
    assert {event.event_type for event in events} >= {"trial_updated", "run_updated"}
    assert any(
        event.trial is not None and event.trial.error_type == "LeaseExpired" for event in events
    )


async def test_cancel_run_interrupts_active_trials_and_closes_stream(
    live_client: AsyncClient,
    integration_settings: Settings,
    engine: AsyncEngine,
    tmp_path: Path,
    redis_client: Redis,
) -> None:
    run_id = await _create_run(live_client, cases=2, k=5, delay_ms=5000)
    ready = asyncio.Event()
    async with asyncio.TaskGroup() as tasks:
        consumer = tasks.create_task(_consume_events(live_client, run_id, ready))
        async with asyncio.timeout(5):
            await ready.wait()
        with _worker(integration_settings, tmp_path, "cancel"):
            await _wait_for_trials(
                engine, run_id, lambda trials: any(t.status == TrialStatus.RUNNING for t in trials)
            )
            response = await live_client.post(f"/api/v1/runs/{run_id}/cancel")
            assert response.status_code == 200, response.text
            assert response.json()["run"]["status"] == "cancelled"
            assert 6 <= response.json()["cancelled_pending_trials"] < 10
            async with asyncio.timeout(3):
                events = await consumer
                await _wait_for_trials(
                    engine,
                    run_id,
                    lambda trials: all(t.status == TrialStatus.CANCELLED for t in trials),
                )
    assert events[-1].event_type == "done"
    assert events[-1].run_status == EvalRunStatus.CANCELLED
    assert any(
        event.event_type == "run_updated" and event.run_status == EvalRunStatus.CANCELLED
        for event in events
    )

    assert (await live_client.post(f"/api/v1/runs/{run_id}/cancel")).status_code == 409
    assert (await live_client.post(f"/api/v1/runs/{uuid4()}/cancel")).status_code == 404
    assert (await live_client.get(f"/api/v1/runs/{uuid4()}/events")).status_code == 404
    terminal = await _consume_events(live_client, run_id, asyncio.Event())
    assert [event.event_type for event in terminal] == ["snapshot", "done"]


async def test_sse_keepalive_without_worker(live_client: AsyncClient) -> None:
    run_id = await _create_run(live_client, cases=1, k=1, delay_ms=10)
    async with (
        asyncio.timeout(3),
        live_client.stream("GET", f"/api/v1/runs/{run_id}/events") as response,
    ):
        response.raise_for_status()
        async for line in response.aiter_lines():
            if line == ": keepalive":
                return
    pytest.fail("SSE closed before its first keepalive")


async def test_sse_closes_if_terminal_change_is_committed_without_redis_event(
    live_client: AsyncClient,
    engine: AsyncEngine,
) -> None:
    run_id = await _create_run(live_client, cases=1, k=1, delay_ms=10)
    ready = asyncio.Event()
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        consumer = tasks.create_task(_consume_events(live_client, run_id, ready))
        await ready.wait()
        # Simulate a process exiting after the commit, before the Pub/Sub publication.
        await SchedulerStore(create_session_factory(engine)).cancel_run(run_id)
    events = consumer.result()
    assert [event.event_type for event in events] == ["snapshot", "run_updated", "done"]
    assert events[-1].run_status == EvalRunStatus.CANCELLED
