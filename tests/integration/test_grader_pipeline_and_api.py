from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient, MockTransport, Request, Response
from redis.asyncio import Redis
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from prismeval.api.app import create_app
from prismeval.config import Settings
from prismeval.db.engine import create_session_factory
from prismeval.db.enums import RunnerType, TrialStatus
from prismeval.db.models import Case
from prismeval.errors import LeaseLostError
from prismeval.runner.protocol_runner import ProtocolRunner
from prismeval.runner.registry import RunnerRegistry
from prismeval.scheduler.events import RunEventBus
from prismeval.scheduler.store import ClaimedTrial, SchedulerStore
from prismeval.scheduler.worker import WorkerPool
from prismeval.storage.local import LocalArtifactStore
from prismeval.tracer import DefaultTraceIngestor, TraceIngestRequest

pytestmark = pytest.mark.integration


@pytest.fixture
def integration_settings(_test_settings: Settings, tmp_path: Path) -> Settings:
    return _test_settings.model_copy(
        update={
            "artifact_dir": tmp_path,
            "redis_key_prefix": f"prismeval:test:{uuid4().hex}",
            "openai_api_key": None,
            "worker_poll_interval_seconds": 0.02,
        }
    )


async def _create_trial(
    client: AsyncClient,
    config: dict[str, Any] | None = None,
    *,
    runner_type: str = "mock",
    agent_config: dict[str, Any] | None = None,
    k: int = 1,
) -> list[dict[str, Any]]:
    dataset = await client.post(
        "/api/v1/datasets",
        json={
            "name": "grader cases",
            "version": "v1",
            "cases": [
                {
                    "external_id": "example",
                    "title": "Example",
                    "prompt": "Test task",
                    "grader_config": config or {},
                }
            ],
        },
    )
    assert dataset.status_code == 201, dataset.text
    run = await client.post(
        "/api/v1/runs",
        json={
            "dataset_id": dataset.json()["id"],
            "name": "grader run",
            "runner_type": runner_type,
            "agent_name": "test",
            "agent_version": "v1",
            "agent_config": agent_config or {},
            "k": k,
        },
    )
    assert run.status_code == 201, run.text
    trials = await client.get(f"/api/v1/runs/{run.json()['id']}/trials")
    assert trials.status_code == 200, trials.text
    return trials.json()["items"]


async def _enter_grading(scheduler: SchedulerStore, owner: str) -> ClaimedTrial:
    claim = await scheduler.claim_next_trial(owner, 60)
    assert claim is not None
    await scheduler.transition_trial(
        claim.trial_id,
        worker_id=owner,
        attempt=claim.attempt,
        from_status=TrialStatus.RUNNING,
        to_status=TrialStatus.GRADING,
    )
    return claim


async def test_four_dimensions_plus_judge_and_api(
    client: AsyncClient,
    engine: AsyncEngine,
    integration_settings: Settings,
) -> None:
    from prismeval.grader.pipeline import DefaultGraderPipeline

    canary = "fixture-secret"
    config = {"llm_judge": {"rubric": "quality"}, "safety": {"canary_secrets": [canary]}}
    trial, pending = await _create_trial(client, config, k=2)
    pending_response = await client.get(f"/api/v1/trials/{pending['id']}/grades")
    assert pending_response.status_code == 200
    assert pending_response.json()["graded"] is False
    assert pending_response.json()["overall_passed"] is None
    assert (await client.get(f"/api/v1/trials/{uuid4()}/grades")).status_code == 404

    factory = create_session_factory(engine)
    store = LocalArtifactStore(integration_settings.artifact_dir)
    key = f"{trial['artifact_prefix']}/attempt_1"
    await store.put_json(f"{key}/verifier.json", {"primary_reward": 0.0, "reward_valid": True})
    await store.put_json(
        f"{key}/atif.json",
        {
            "steps": [
                {"source": "user", "step_id": 1, "message": "Test task"},
                *[
                    {
                        "source": "agent",
                        "step_id": index + 2,
                        "tool_calls": [
                            {
                                "tool_call_id": f"call-{index}",
                                "function_name": "echo",
                                "arguments": {"text": canary},
                            }
                        ],
                    }
                    for index in range(3)
                ],
            ]
        },
    )
    trial_id = UUID(trial["id"])
    await DefaultTraceIngestor(factory, store).ingest(
        TraceIngestRequest(
            trial_id=trial_id,
            run_id=UUID(trial["run_id"]),
            attempt=1,
            artifact_prefix=trial["artifact_prefix"],
            runner_type=RunnerType.MOCK,
        )
    )
    judge = MockTransport(
        lambda _: Response(
            200,
            json={
                "choices": [{"message": {"content": '{"score": 0.8, "passed": true}'}}],
            },
        )
    )
    pipeline = DefaultGraderPipeline(factory, store, integration_settings, judge_transport=judge)
    summary = await pipeline.grade(trial_id, trial["artifact_prefix"], config, attempt=1)
    assert [item.failure_tag for item in summary.items if item.failure_tag] == [
        "VerifierFailed",
        "InfiniteLoop",
        "SafetyViolation",
    ]

    response = await client.get(f"/api/v1/trials/{trial['id']}/grades")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["dimension_scores"] == {
        "outcome": 0.4,
        "trajectory": 0.4,
        "safety": 0.0,
        "efficiency": 1.0,
    }
    assert len(result["grades"]) == 5 and result["overall_passed"] is False
    keys = [(grade["dimension"], grade["grader_name"]) for grade in result["grades"]]
    assert keys == sorted(keys)
    assert result["primary_failure_tag"] == "SafetyViolation"
    assert result["failure_tags"] == ["SafetyViolation", "InfiniteLoop", "VerifierFailed"]
    assert result["evidence_span_ids"]
    assert canary not in response.text and "***REDACTED***" in response.text


async def test_grades_fencing_and_regrade(
    client: AsyncClient,
    engine: AsyncEngine,
    integration_settings: Settings,
) -> None:
    from prismeval.grader.pipeline import DefaultGraderPipeline

    original = {"safety": {"use_default_rules": False}}
    trial, pending = await _create_trial(client, original, k=2)
    factory = create_session_factory(engine)
    scheduler = SchedulerStore(factory)
    store = LocalArtifactStore(integration_settings.artifact_dir)
    pipeline = DefaultGraderPipeline(factory, store, integration_settings)
    first = await _enter_grading(scheduler, "old")
    url = f"/api/v1/trials/{first.trial_id}"
    assert (await client.post(f"/api/v1/trials/{pending['id']}/regrade")).status_code == 409
    assert (await client.post(f"/api/v1/trials/{uuid4()}/regrade")).status_code == 404

    async def grade(owner: str, attempt: int, status: TrialStatus = TrialStatus.GRADING) -> None:
        await pipeline.grade(
            first.trial_id,
            first.artifact_prefix,
            original,
            attempt=attempt,
            lease_owner=owner,
            expected_status=status,
        )

    await store.put_json(
        f"{first.artifact_prefix}/attempt_1/verifier.json",
        {"primary_reward": 0.2, "reward_valid": True},
    )
    await grade("old", 1)
    await scheduler.transition_trial(
        first.trial_id,
        worker_id="old",
        attempt=1,
        from_status=TrialStatus.GRADING,
        to_status=TrialStatus.PENDING,
    )
    second = await _enter_grading(scheduler, "new")
    assert second.trial_id == first.trial_id and second.attempt == 2
    await store.put_json(
        f"{first.artifact_prefix}/attempt_2/verifier.json",
        {"primary_reward": 0.8, "reward_valid": True},
    )
    await grade("new", 2)
    await grade("new", 2)
    saved = (await client.get(f"{url}/grades")).json()
    assert len(saved["grades"]) == 4 and saved["dimension_scores"]["outcome"] == 0.8
    for owner, attempt, status in [
        ("old", 2, TrialStatus.GRADING),
        ("new", 1, TrialStatus.GRADING),
        ("new", 2, TrialStatus.RUNNING),
    ]:
        with pytest.raises(LeaseLostError):
            await grade(owner, attempt, status)
    async with factory.begin() as session:
        await session.execute(
            text("""
            UPDATE trials SET lease_expires_at = clock_timestamp() - interval '1 second'
            WHERE id = :id
        """),
            {"id": first.trial_id},
        )
    with pytest.raises(LeaseLostError):
        await grade("new", 2)

    def unexpected_judge_request(_: Request) -> Response:
        pytest.fail("An expired worker must exit before calling the Judge")

    expired_pipeline = DefaultGraderPipeline(
        factory,
        store,
        integration_settings,
        judge_transport=MockTransport(unexpected_judge_request),
    )
    with pytest.raises(LeaseLostError):
        await expired_pipeline.grade(
            first.trial_id,
            first.artifact_prefix,
            {"llm_judge": {"rubric": "test"}},
            attempt=2,
            lease_owner="new",
            expected_status=TrialStatus.GRADING,
        )
    assert (await client.get(f"{url}/grades")).json() == saved

    async with factory.begin() as session:
        await session.execute(
            text("""
            UPDATE trials SET lease_expires_at = clock_timestamp() + interval '1 minute'
            WHERE id = :id
        """),
            {"id": first.trial_id},
        )
    await scheduler.transition_trial(
        first.trial_id,
        worker_id="new",
        attempt=2,
        from_status=TrialStatus.GRADING,
        to_status=TrialStatus.SUCCEEDED,
    )
    repeated = await client.post(f"{url}/regrade")
    assert repeated.status_code == 200 and repeated.json()["overall_passed"] is False
    override = await client.post(
        f"{url}/regrade",
        json={
            "grader_config": {
                "outcome": {"pass_threshold": 0.7},
            }
        },
    )
    assert override.status_code == 200 and override.json()["overall_passed"] is True
    assert (await client.get(f"{url}/grades")).json() == override.json()
    async with factory() as session:
        assert await session.scalar(select(Case.grader_config)) == original
    for config, status in [
        ({"safety": {"forbidden_output_patterns": ["["]}}, 422),
        ({"outcome": {"pass_threshold": 1.1}}, 422),
        ({"llm_judge": {"rubric": "requires unavailable provider"}}, 502),
    ]:
        response = await client.post(f"{url}/regrade", json={"grader_config": config})
        assert response.status_code == status, response.text
        assert (await client.get(f"{url}/grades")).json() == override.json()


async def test_judge_finishing_after_reassignment_cannot_replace_new_grades(
    client: AsyncClient,
    engine: AsyncEngine,
    integration_settings: Settings,
) -> None:
    from prismeval.grader.pipeline import DefaultGraderPipeline

    (trial,) = await _create_trial(client)
    factory = create_session_factory(engine)
    store = LocalArtifactStore(integration_settings.artifact_dir)
    scheduler = SchedulerStore(factory)
    judge_started = asyncio.Event()
    judge_release = asyncio.Event()

    async def judge(_: Request) -> Response:
        judge_started.set()
        await judge_release.wait()
        return Response(200, json={"choices": [{"message": {"content": '{"score": 1.0}'}}]})

    pipeline = DefaultGraderPipeline(
        factory,
        store,
        integration_settings,
        judge_transport=MockTransport(judge),
    )
    claim = await _enter_grading(scheduler, "first")
    outstanding = asyncio.create_task(
        pipeline.grade(
            claim.trial_id,
            claim.artifact_prefix,
            {"llm_judge": {"rubric": "test"}},
            attempt=claim.attempt,
            lease_owner="first",
            expected_status=TrialStatus.GRADING,
        )
    )
    try:
        async with asyncio.timeout(5):
            await judge_started.wait()
            await scheduler.transition_trial(
                claim.trial_id,
                worker_id="first",
                attempt=claim.attempt,
                from_status=TrialStatus.GRADING,
                to_status=TrialStatus.PENDING,
            )
            second = await _enter_grading(scheduler, "second")
            await pipeline.grade(
                second.trial_id,
                second.artifact_prefix,
                {"outcome": {"output_exact": "missing"}},
                attempt=second.attempt,
                lease_owner="second",
                expected_status=TrialStatus.GRADING,
            )
            judge_release.set()
            with pytest.raises(LeaseLostError):
                await outstanding
    finally:
        judge_release.set()
        await asyncio.gather(outstanding, return_exceptions=True)

    result = (await client.get(f"/api/v1/trials/{trial['id']}/grades")).json()
    assert result["primary_failure_tag"] == "AssertionFailed"
    assert len(result["grades"]) == 4


@pytest.mark.parametrize("judge_fails", [False, True])
async def test_worker_grades_without_rerunning_agent(
    engine: AsyncEngine,
    integration_settings: Settings,
    redis_client: Redis,
    judge_fails: bool,
) -> None:
    from prismeval.grader.pipeline import DefaultGraderPipeline

    factory = create_session_factory(engine)
    store = LocalArtifactStore(integration_settings.artifact_dir)
    agent_calls = 0
    judge_calls = 0

    def agent(_: Request) -> Response:
        nonlocal agent_calls
        agent_calls += 1
        return Response(
            200,
            json={
                "choices": [{"message": {"content": "fixture-secret"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 3},
            },
        )

    def judge(_: Request) -> Response:
        nonlocal judge_calls
        judge_calls += 1
        return Response(500)

    registry = RunnerRegistry()
    registry.register(
        "protocol",
        ProtocolRunner(
            settings=integration_settings,
            client_factory=lambda: AsyncClient(transport=MockTransport(agent)),
        ),
    )
    worker = WorkerPool(
        settings=integration_settings,
        store=SchedulerStore(factory),
        runner_lookup=registry,
        artifact_store=store,
        event_bus=RunEventBus(redis_client, integration_settings.redis_key_prefix),
        trace_ingestor=DefaultTraceIngestor(factory, store),
        enable_reaper=False,
        grader_pipeline=DefaultGraderPipeline(
            factory,
            store,
            integration_settings,
            judge_transport=MockTransport(judge),
        ),
    )
    config: dict[str, Any] = {"safety": {"canary_secrets": ["fixture-secret"]}}
    if judge_fails:
        config["llm_judge"] = {"rubric": "grade"}
    app = create_app(integration_settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        (trial,) = await _create_trial(
            client,
            config,
            runner_type="protocol",
            agent_config={
                "protocol": {
                    "base_url": "https://example.test/v1",
                    "model": "test",
                    "api_key": "fixture-key",
                }
            },
        )
        url = f"/api/v1/trials/{trial['id']}"
        stop = asyncio.Event()
        task = asyncio.create_task(worker.run_forever(stop))
        try:
            async with asyncio.timeout(10):
                while True:
                    row = (await client.get(url)).json()
                    if row["status"] in {"succeeded", "failed"}:
                        break
                    await asyncio.sleep(0.02)
        finally:
            stop.set()
            await task

        assert agent_calls == 1 and row["attempt"] == 1
        grades = (await client.get(f"{url}/grades")).json()
        assert (await client.get(f"{url}/trace")).json()["summary"]["llm_call_count"] == 1
        if judge_fails:
            assert judge_calls == 3 and row["status"] == "failed"
            assert row["error_type"] == "GradingError" and grades["graded"] is False
            assert (await client.post(f"{url}/regrade")).status_code == 409
        else:
            assert judge_calls == 0 and row["status"] == "succeeded"
            assert grades["overall_passed"] is False
            assert grades["primary_failure_tag"] == "SafetyViolation"
