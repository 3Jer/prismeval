from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from prismeval.config import Settings
from prismeval.db.engine import create_session_factory
from prismeval.db.enums import RunnerType, TrialStatus
from prismeval.db.models import Trial
from prismeval.db.types import db_now_plus_seconds
from prismeval.errors import (
    ExecutionTimeoutError,
    FatalExecutionError,
    LeaseLostError,
    RetryableExecutionError,
)
from prismeval.runner.base import RunnerResult, TrialExecutionRequest
from prismeval.runner.mock_runner import MockRunner
from prismeval.runner.registry import RunnerRegistry
from prismeval.scheduler.events import RunEventBus
from prismeval.scheduler.store import SchedulerStore, TrialMetrics
from prismeval.scheduler.worker import WorkerPool
from prismeval.storage.base import ArtifactStore
from prismeval.storage.local import LocalArtifactStore

pytestmark = pytest.mark.integration


@pytest.fixture
def integration_settings(_test_settings: Settings, tmp_path: Path) -> Settings:
    return _test_settings.model_copy(
        update={
            "artifact_dir": tmp_path,
            "redis_key_prefix": f"prismeval:test:{uuid4().hex}",
        }
    )


async def create_trial(client: AsyncClient, runner: str = "mock", **options: Any) -> dict[str, Any]:
    dataset = await client.post(
        "/api/v1/datasets",
        json={
            "name": "traces",
            "version": "v1",
            "cases": [
                {"external_id": "sample", "title": "Case", "prompt": "private prompt"},
            ],
        },
    )
    assert dataset.status_code == 201, dataset.text
    run = await client.post(
        "/api/v1/runs",
        json={
            "name": "trace run",
            "dataset_id": dataset.json()["id"],
            "runner_type": runner,
            "agent_name": runner,
            "agent_version": "v1",
            **options,
        },
    )
    assert run.status_code == 201, run.text
    return (await client.get(f"/api/v1/runs/{run.json()['id']}/trials")).json()["items"][0]


async def test_atif_hot_cold_and_api(
    client: AsyncClient, engine: AsyncEngine, integration_settings: Settings
) -> None:
    from prismeval.tracer import DefaultTraceIngestor, TraceIngestRequest

    trial = await create_trial(client, "harbor")
    url = f"/api/v1/trials/{trial['id']}"
    empty = await client.get(f"{url}/trace")
    assert empty.status_code == 200 and empty.json()["spans"] == []
    assert (await client.get(url)).status_code == 200

    store = LocalArtifactStore(integration_settings.artifact_dir)
    key = f"{trial['artifact_prefix']}/attempt_1"
    prompt = "prompt secret " * 300
    output = "tool secret " * 300
    verifier_log = "verifier secret " * 300
    patch = "patch secret " * 300
    await store.put_json(
        f"{key}/atif.json",
        {
            "steps": [
                {"source": "user", "step_id": 1, "message": prompt},
                {
                    "source": "agent",
                    "step_id": 2,
                    "model_name": "m",
                    "metrics": {
                        "prompt_tokens": 100,
                        "cached_tokens": 40,
                        "completion_tokens": 10,
                        "cost_usd": 0.0025,
                    },
                    "tool_calls": [
                        {"tool_call_id": "x", "function_name": "inspect", "arguments": {"q": "hi"}}
                    ],
                    "observation": {"results": [{"source_call_id": "x", "content": output}]},
                },
            ],
            "extra": {
                "events": [{"type": "compact_event", "turn": 1, "summary": "compact secret"}]
            },
        },
    )
    await store.append_jsonl(
        f"{key}/events.jsonl",
        {
            "type": "llm_response",
            "turn": 1,
            "latency_ms": 15,
        },
    )
    await store.put_json(
        f"{key}/verifier.json",
        {
            "reward_valid": True,
            "primary_reward": 1.0,
            "stdout": verifier_log,
        },
    )
    await store.put_bytes(f"{key}/patch.diff", patch.encode())
    request = TraceIngestRequest(
        trial_id=UUID(trial["id"]),
        run_id=UUID(trial["run_id"]),
        attempt=1,
        artifact_prefix=trial["artifact_prefix"],
        runner_type=RunnerType.HARBOR,
    )
    result = await DefaultTraceIngestor(create_session_factory(engine), store).ingest(request)
    assert result.source == "atif" and result.span_count == 6 and result.payload_count == 5

    response = await client.get(f"{url}/trace")
    assert response.status_code == 200, response.text
    tree = response.json()
    assert not any(
        secret in response.text
        for secret in (
            "prompt secret",
            "tool secret",
            "verifier secret",
            "patch secret",
            "compact secret",
        )
    )
    assert tree["summary"]["input_tokens"] == 100
    assert tree["summary"]["cache_hit_rate"] == 0.4
    assert tree["summary"]["cost_usd"] == "0.002500"
    (root,) = tree["spans"]
    turn, verifier = root["children"]
    assert [child["span_type"] for child in turn["children"]] == [
        "llm_call",
        "tool_call",
        "compact_event",
    ]
    assert turn["children"][0]["latency_ms"] == 15
    for view in ("tree", "flat"):
        filtered = (
            await client.get(f"{url}/trace", params={"view": view, "span_type": "tool_call"})
        ).json()
        (tool,) = filtered["spans"]
        assert tool["children"] == [] and filtered["summary"] == tree["summary"]

    async def payload(span: dict[str, Any]) -> Any:
        result = await client.get(f"{url}/spans/{span['span_id']}/payload")
        assert result.status_code == 200, result.text
        return result.json()["payload"]

    assert (await payload(root))["instruction"] == prompt
    assert (await payload(root))["patch_diff"] == patch
    assert (await payload(tool))["output"] == output
    assert (await payload(verifier))["stdout"] == verifier_log
    assert await payload(turn) is None
    assert (await client.get(f"{url}/spans/{'a' * 16}/payload")).status_code == 404
    assert (await client.get(f"/api/v1/trials/{uuid4()}/trace")).status_code == 404
    await store.delete(result.payload_key)
    assert (await client.get(f"{url}/spans/{root['span_id']}/payload")).status_code == 404


async def test_reentry_and_fencing(
    client: AsyncClient, engine: AsyncEngine, integration_settings: Settings
) -> None:
    from prismeval.tracer import DefaultTraceIngestor, TraceIngestRequest

    trial = await create_trial(client)
    factory = create_session_factory(engine)
    scheduler = SchedulerStore(factory)
    store = LocalArtifactStore(integration_settings.artifact_dir)
    ingestor = DefaultTraceIngestor(factory, store)
    claim = await scheduler.claim_next_trial("old", 60)
    assert claim is not None
    first = TraceIngestRequest(
        trial_id=claim.trial_id,
        run_id=claim.run_id,
        attempt=claim.attempt,
        artifact_prefix=claim.artifact_prefix,
        runner_type=RunnerType.MOCK,
        prompt="first",
        lease_owner="old",
        expected_status=TrialStatus.RUNNING,
    )
    await ingestor.ingest(first)
    await scheduler.transition_trial(
        claim.trial_id,
        worker_id="old",
        attempt=1,
        from_status=TrialStatus.RUNNING,
        to_status=TrialStatus.PENDING,
    )
    second = await scheduler.claim_next_trial("new", 60)
    assert second is not None and second.attempt == 2
    request = first.model_copy(update={"attempt": 2, "lease_owner": "new", "prompt": "second"})
    await ingestor.ingest(request)
    await ingestor.ingest(request.model_copy(update={"lease_owner": None, "expected_status": None}))
    for stale in [
        first,
        request.model_copy(update={"lease_owner": "old"}),
        request.model_copy(update={"expected_status": TrialStatus.GRADING}),
    ]:
        with pytest.raises(LeaseLostError):
            await ingestor.ingest(stale.model_copy(update={"prompt": "stale"}))
    async with factory.begin() as session:
        await session.execute(
            update(Trial)
            .where(Trial.id == claim.trial_id)
            .values(lease_expires_at=db_now_plus_seconds(-1))
        )
    with pytest.raises(LeaseLostError):
        await ingestor.ingest(request.model_copy(update={"prompt": "expired"}))

    url = f"/api/v1/trials/{trial['id']}"
    (root,) = (await client.get(f"{url}/trace")).json()["spans"]
    assert root["attributes"]["prismeval.attempt"] == 2
    assert (await client.get(f"{url}/spans/{root['span_id']}/payload")).json()["payload"][
        "instruction"
    ] == "second"


async def test_same_attempt_commit_failure_preserves_indexed_payload(
    client: AsyncClient, engine: AsyncEngine, integration_settings: Settings
) -> None:
    from prismeval.tracer import DefaultTraceIngestor, TraceIngestRequest

    trial = await create_trial(client)
    request = TraceIngestRequest(
        trial_id=UUID(trial["id"]),
        run_id=UUID(trial["run_id"]),
        attempt=1,
        artifact_prefix=trial["artifact_prefix"],
        runner_type=RunnerType.MOCK,
        prompt="original",
    )
    store = LocalArtifactStore(integration_settings.artifact_dir)
    first = await DefaultTraceIngestor(create_session_factory(engine), store).ingest(request)
    original = await store.get_bytes(first.payload_key)

    class RejectCommit(AsyncSession):
        async def commit(self) -> None:
            raise RuntimeError("injected commit failure")

    factory = async_sessionmaker(engine, class_=RejectCommit)
    with pytest.raises(RuntimeError, match="injected commit failure"):
        await DefaultTraceIngestor(factory, store).ingest(
            request.model_copy(update={"prompt": "replacement"})
        )
    assert (await store.get_bytes(first.payload_key)).startswith(original)
    url = f"/api/v1/trials/{trial['id']}"
    (root,) = (await client.get(f"{url}/trace")).json()["spans"]
    assert (await client.get(f"{url}/spans/{root['span_id']}/payload")).json()["payload"][
        "instruction"
    ] == "original"

    file_after_failure = await store.get_bytes(first.payload_key)
    replacement = request.model_copy(update={"prompt": "replacement"})
    await DefaultTraceIngestor(create_session_factory(engine), store).ingest(replacement)
    assert await store.get_bytes(first.payload_key) == file_after_failure
    assert (await client.get(f"{url}/spans/{root['span_id']}/payload")).json()["payload"][
        "instruction"
    ] == "replacement"


async def test_repeated_cancellation_waits_for_cold_write_and_rolls_back(
    client: AsyncClient, engine: AsyncEngine, integration_settings: Settings
) -> None:
    from prismeval.tracer import DefaultTraceIngestor, TraceIngestRequest

    trial = await create_trial(client)
    started = asyncio.Event()
    release = asyncio.Event()

    class PausedStore(LocalArtifactStore):
        async def put_bytes(self, key: str, data: bytes) -> str:
            started.set()
            await release.wait()
            return await super().put_bytes(key, data)

    store = PausedStore(integration_settings.artifact_dir)
    ingestor = DefaultTraceIngestor(create_session_factory(engine), store)
    request = TraceIngestRequest(
        trial_id=UUID(trial["id"]),
        run_id=UUID(trial["run_id"]),
        attempt=1,
        artifact_prefix=trial["artifact_prefix"],
        runner_type=RunnerType.MOCK,
        prompt="cancelled",
    )
    task = asyncio.create_task(ingestor.ingest(request))
    try:
        async with asyncio.timeout(3):
            await started.wait()
            for _ in range(2):
                task.cancel()
                await asyncio.sleep(0)
            assert not task.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)

    assert await store.exists(f"{trial['artifact_prefix']}/attempt_1/trace_payloads.jsonl")
    tree = (await client.get(f"/api/v1/trials/{trial['id']}/trace")).json()
    assert tree["spans"] == []


class PartialRunner(MockRunner):
    def __init__(self, mode: str) -> None:
        super().__init__()
        self.mode = mode

    async def run(
        self, request: TrialExecutionRequest, artifact_store: ArtifactStore
    ) -> RunnerResult:
        key = f"{request.artifact_prefix}/attempt_{request.attempt}"
        if self.mode in {"damaged", "damaged_failure"}:
            await artifact_store.put_bytes(f"{key}/atif.json", b"malformed")
            if self.mode == "damaged":
                return RunnerResult()
            raise FatalExecutionError("original failure")
        await artifact_store.append_jsonl(
            f"{key}/events.jsonl",
            {
                "type": "llm_response",
                "turn": 1,
                "message": "partial",
                "tool_calls": [{"id": "1", "name": "lookup", "arguments": {}}],
            },
        )
        if self.mode == "events":
            await artifact_store.append_jsonl(
                f"{key}/events.jsonl",
                {
                    "type": "tool_result",
                    "turn": 1,
                    "tool_name": "lookup",
                    "tool_call_id": "1",
                    "content": "ok",
                },
            )
            await artifact_store.append_jsonl(
                f"{key}/events.jsonl", {"type": "llm_response", "turn": 2, "message": "done"}
            )
            return RunnerResult()
        if self.mode == "timeout":
            raise ExecutionTimeoutError("original timeout")
        if self.mode == "exhausted":
            raise RetryableExecutionError("original retry failure")
        raise FatalExecutionError("original failure")


@pytest.mark.parametrize(
    ("mode", "status", "error_type", "source"),
    [
        ("mock", "succeeded", None, "fallback"),
        ("events", "succeeded", None, "events"),
        ("fatal", "failed", "FatalExecutionError", "events"),
        ("timeout", "timeout", "ExecutionTimeout", "events"),
        ("exhausted", "failed", "RetryableExecutionError", "events"),
        ("damaged", "failed", "TraceParseError", None),
        ("damaged_failure", "failed", "FatalExecutionError", None),
    ],
)
async def test_worker_traces(
    client: AsyncClient,
    engine: AsyncEngine,
    redis_client: Redis,
    integration_settings: Settings,
    mode: str,
    status: str,
    error_type: str | None,
    source: str | None,
) -> None:
    from prismeval.tracer import DefaultTraceIngestor

    factory = create_session_factory(engine)
    scheduler = SchedulerStore(factory)
    artifact_store = LocalArtifactStore(integration_settings.artifact_dir)
    registry = RunnerRegistry()
    registry.register("mock", MockRunner() if mode == "mock" else PartialRunner(mode))

    worker = WorkerPool(
        integration_settings,
        scheduler,
        registry,
        artifact_store,
        RunEventBus(redis_client, integration_settings.redis_key_prefix),
        worker_id="tracer-worker",
        enable_reaper=False,
        trace_ingestor=DefaultTraceIngestor(factory, artifact_store),
    )
    trial = await create_trial(client, "mock", max_attempts=1)
    claimed = await scheduler.claim_next_trial(worker.worker_id, integration_settings.lease_seconds)
    assert claimed is not None
    await worker._process(claimed)

    url = f"/api/v1/trials/{trial['id']}"
    state = (await client.get(url)).json()
    assert state["status"] == status and state["error_type"] == error_type
    if mode == "timeout":
        assert state["duration_ms"] is not None and state["turn_count"] == 1
        grades = (await client.get(f"{url}/grades")).json()
        assert grades["primary_failure_tag"] == "ExecutionTimeout"
        assert grades["failure_tags"] == ["ExecutionTimeout"]
    tree = (await client.get(f"{url}/trace")).json()
    if source is None:
        assert tree["spans"] == []
        return
    (root,) = tree["spans"]
    assert root["attributes"]["prismeval.source"] == source
    if mode == "events":
        flat = (await client.get(f"{url}/trace", params={"view": "flat"})).json()
        assert flat["summary"]["llm_call_count"] == 2 and flat["summary"]["tool_call_count"] == 1
        for span in flat["spans"]:
            if span["span_type"] in {"llm_call", "tool_call"}:
                result = await client.get(f"{url}/spans/{span['span_id']}/payload")
                assert result.status_code == 200 and result.json()["payload"]


@pytest.mark.parametrize("reported", ["0", "0.02"])
async def test_estimated_cost_fenced_backfill(
    client: AsyncClient, engine: AsyncEngine, integration_settings: Settings, reported: str
) -> None:
    from prismeval.tracer import DefaultTraceIngestor, TraceIngestRequest

    await create_trial(client, "harbor")
    factory = create_session_factory(engine)
    scheduler = SchedulerStore(factory)
    claim = await scheduler.claim_next_trial("worker", 60)
    assert claim is not None
    await scheduler.transition_trial(
        claim.trial_id,
        worker_id="worker",
        attempt=claim.attempt,
        from_status=TrialStatus.RUNNING,
        to_status=TrialStatus.GRADING,
        metrics=TrialMetrics(cost_usd=Decimal(reported)),
    )
    store = LocalArtifactStore(integration_settings.artifact_dir)
    await store.append_jsonl(
        f"{claim.artifact_prefix}/attempt_{claim.attempt}/events.jsonl",
        {"type": "llm_response", "model": "gpt-4o", "usage": {"input_tokens": 1000}},
    )
    request = TraceIngestRequest(
        trial_id=claim.trial_id,
        run_id=claim.run_id,
        attempt=claim.attempt,
        artifact_prefix=claim.artifact_prefix,
        runner_type=RunnerType.HARBOR,
        lease_owner="worker",
        expected_status=TrialStatus.GRADING,
    )
    ingestor = DefaultTraceIngestor(factory, store)
    with pytest.raises(LeaseLostError):
        await ingestor.ingest(request.model_copy(update={"lease_owner": "stale"}))
    async with factory() as session:
        assert (await session.get(Trial, claim.trial_id)).cost_usd == Decimal(reported)
    await ingestor.ingest(request)
    async with factory() as session:
        trial = await session.get(Trial, claim.trial_id)
        assert trial.cost_usd == (Decimal(reported) or Decimal("0.0025"))
        assert trial.status == TrialStatus.GRADING
