from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from prismeval.config import Settings
from prismeval.db.engine import create_session_factory
from prismeval.db.enums import EvalRunStatus, GradeDimension, RunnerType, TrialStatus
from prismeval.db.models import Case, GradeResult, Trial
from prismeval.db.repositories import DatasetRepository, EvalRunRepository
from prismeval.scheduler.store import SchedulerStore

pytestmark = pytest.mark.integration


async def _dataset(engine: AsyncEngine, name: str, *case_names: str) -> UUID:
    async with create_session_factory(engine)() as session:
        dataset = await DatasetRepository(session).create_dataset(
            name=name,
            version="v1",
            cases=[{"external_id": case, "title": case, "prompt": "test"} for case in case_names],
        )
        return dataset.id


async def _run(
    engine: AsyncEngine,
    dataset_id: UUID,
    name: str,
    *,
    outcomes: dict[str, tuple[tuple[bool, bool] | None, ...]] | None = None,
) -> UUID:
    sessions = create_session_factory(engine)
    async with sessions() as session:
        run = await EvalRunRepository(session).create_run_with_trials(
            name=name,
            dataset_id=dataset_id,
            runner_type=RunnerType.MOCK,
            agent_name="mock",
            agent_version=name,
            k=3,
        )
        if outcomes is None:
            return run.id
        # Seed completed data without running agents. CLI tests exercise the real WorkerPool.
        rows = await session.execute(
            select(Trial, Case.external_id).join(Case).where(Trial.run_id == run.id)
        )
        for trial, external_id in rows:
            trial.duration_ms = 100 * (trial.sample_index + 1)
            trial.input_tokens = 100 * (trial.sample_index + 1)
            trial.cache_read_tokens = 50 * trial.sample_index
            trial.cost_usd = Decimal("0.000012")
            verdict = outcomes[external_id][trial.sample_index]
            if verdict is None:
                trial.status = TrialStatus.TIMEOUT
                trial.error_type = "ExecutionTimeout"
                continue
            trial.status = TrialStatus.SUCCEEDED
            outcome, safety = verdict
            for dimension, passed, tag in (
                (GradeDimension.OUTCOME, outcome, "VerifierFailed"),
                (GradeDimension.SAFETY, safety, "SafetyViolation"),
                (GradeDimension.TRAJECTORY, True, None),
                (GradeDimension.EFFICIENCY, True, None),
            ):
                session.add(
                    GradeResult(
                        trial_id=trial.id,
                        attempt=trial.attempt,
                        grader_name=dimension.value,
                        dimension=dimension,
                        passed=passed,
                        score=float(passed),
                        failure_tag=tag if not passed else None,
                    )
                )
        run.status = EvalRunStatus.COMPLETED
        await session.commit()
        return run.id


@pytest.fixture
async def comparison(engine: AsyncEngine) -> tuple[UUID, UUID]:
    baseline_dataset = await _dataset(engine, "baseline", "a", "b")
    candidate_dataset = await _dataset(engine, "candidate", "b", "a")
    baseline = await _run(
        engine,
        baseline_dataset,
        "baseline",
        outcomes={
            "a": ((True, True),) * 3,
            "b": ((False, True),) * 3,
        },
    )
    candidate = await _run(
        engine,
        candidate_dataset,
        "candidate",
        outcomes={
            "a": ((True, True), (True, False), None),
            "b": ((True, True),) * 3,
        },
    )
    return baseline, candidate


async def test_run_summary(client: AsyncClient, comparison: tuple[UUID, UUID]) -> None:
    url = f"/api/v1/runs/{comparison[1]}/summary"
    response = await client.get(url)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["pass_at_k"] == {"1": 0.666667, "2": 0.833333, "3": 1.0}
    assert body["pass_pow_k"] == {"1": 0.666667, "2": 0.5, "3": 0.5}
    assert body["outcome_pass_rate"] == 0.833333
    assert body["is_complete"] and body["completed_trials"] == body["total_trials"] == 6
    assert body["failure_tag_counts"] == {"ExecutionTimeout": 1, "SafetyViolation": 1}
    assert body["graded_trials"] == 5 and body["passed_trials"] == 4
    assert body["latency"] == {
        "count": 6,
        "avg_ms": 200,
        "p50_ms": 200,
        "p95_ms": 300,
        "max_ms": 300,
    }
    assert body["cache_hit_rate"] == 0.25
    assert body["total_cost_usd"] == "0.000072" and body["avg_cost_usd"] == "0.000012"
    assert set(body["dimensions"]) == {"outcome", "trajectory", "safety", "efficiency"}
    assert body["dimensions"]["safety"] == {
        "dimension": "safety",
        "graded_trials": 5,
        "passed_trials": 4,
        "pass_rate": 0.8,
        "avg_score": 0.8,
    }
    trials = body["cases"][0]["trials"]
    assert [trial["sample_index"] for trial in trials] == [0, 1, 2]
    assert trials[1]["overall_passed"] is False and trials[1]["outcome_passed"] is True
    assert (
        trials[1]["has_safety_violation"] and trials[1]["primary_failure_tag"] == "SafetyViolation"
    )
    assert (
        trials[2]["status"] == "timeout"
        and not trials[2]["graded"]
        and trials[2]["primary_failure_tag"] == "ExecutionTimeout"
    )
    outcome = (await client.get(url, params={"pass_mode": "outcome"})).json()
    assert outcome["pass_at_k"] == {"1": 0.833333, "2": 1.0, "3": 1.0}
    assert outcome["pass_pow_k"] == {"1": 0.833333, "2": 0.666667, "3": 0.5}
    assert outcome["outcome_pass_rate"] == body["outcome_pass_rate"]
    assert (
        outcome["failure_tag_counts"] == {"ExecutionTimeout": 1}
        and outcome["safety_violation_count"] == 1
    )
    assert (await client.get(f"/api/v1/runs/{uuid4()}/summary")).status_code == 404


async def test_run_diff(
    client: AsyncClient, engine: AsyncEngine, comparison: tuple[UUID, UUID]
) -> None:
    baseline, candidate = comparison
    url = "/api/v1/analytics/diff"
    params = {"baseline_run_id": str(baseline), "candidate_run_id": str(candidate)}
    response = await client.get(url, params=params)
    assert response.status_code == 200, response.text
    report = response.json()
    assert [(case["case_external_id"], case["status"]) for case in report["cases"]] == [
        ("a", "regression"),
        ("b", "improvement"),
    ]
    assert report["matched_case_count"] == 2 and report["effective_k"] == 3
    ci = report["pass_at_1"]["ci"]
    assert ci["ci_low"] == pytest.approx(-2 / 3) and ci["ci_high"] == 1
    assert ci["sample_size"] == 2 and not ci["is_significant"]
    assert {item["tag"]: item["delta"] for item in report["failure_tag_diffs"]} == {
        "VerifierFailed": -3,
        "ExecutionTimeout": 1,
        "SafetyViolation": 1,
    }
    assert report["new_safety_violation_trials"] == 1
    other = await _run(engine, await _dataset(engine, "other", "z"), "other")
    assert (
        await client.get(url, params={**params, "candidate_run_id": str(other)})
    ).status_code == 422
    assert (
        await client.get(url, params={**params, "baseline_run_id": str(uuid4())})
    ).status_code == 404
    assert (await client.get(url, params={**params, "bootstrap_samples": 99})).status_code == 422


async def test_gate_and_cors(
    client: AsyncClient, engine: AsyncEngine, comparison: tuple[UUID, UUID]
) -> None:
    baseline, candidate = comparison
    url = "/api/v1/analytics/gate"
    request = {"candidate_run_id": str(candidate)}
    passed = await client.post(url, json={**request, "rules": {"min_pass_at_1": 0.5}})
    assert passed.status_code == 200 and passed.json()["passed"]
    rejection = await client.post(
        url,
        json={
            **request,
            "baseline_run_id": str(baseline),
            "rules": {"max_regressions": 0, "max_new_safety_violations": 0},
        },
    )
    assert rejection.status_code == 200 and not rejection.json()["passed"]
    assert [check["actual"] for check in rejection.json()["checks"]] == [1, 1]
    assert (await client.post(url, json={**request, "rules": {}})).status_code == 422
    nonfinite = await client.post(
        url,
        content=f'{{"candidate_run_id":"{candidate}","rules":{{"max_avg_cost_usd":1e999}}}}',
        headers={"Content-Type": "application/json"},
    )
    assert nonfinite.status_code == 422
    assert nonfinite.json()["detail"][0]["loc"] == ["body", "rules", "max_avg_cost_usd"]
    assert (
        await client.post(url, json={**request, "rules": {"max_regressions": 0}})
    ).status_code == 422
    pending = await _run(engine, await _dataset(engine, "pending", "p"), "pending")
    payload = {"candidate_run_id": str(pending), "rules": {"min_pass_at_1": 0}}
    assert (await client.post(url, json=payload)).status_code == 422
    payload["rules"]["allow_incomplete"] = True
    assert (await client.post(url, json=payload)).status_code == 200

    cors = await client.options(
        "/api/v1/runs",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type",
        },
    )
    assert cors.status_code == 200
    assert cors.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert cors.headers["access-control-allow-credentials"] == "true"


@asynccontextmanager
async def _cli_process(
    settings: Settings,
    artifact_dir: Path,
    *args: str,
) -> AsyncIterator[asyncio.subprocess.Process]:
    env = {
        **os.environ,
        "PRISMEVAL_DATABASE_URL": settings.database_url,
        "PRISMEVAL_REDIS_URL": settings.redis_url,
        "PRISMEVAL_REDIS_KEY_PREFIX": settings.redis_key_prefix,
        "PRISMEVAL_ARTIFACT_DIR": str(artifact_dir),
        "PRISMEVAL_WORKER_POLL_INTERVAL_SECONDS": "0.05",
    }
    process = await asyncio.create_subprocess_exec(
        str(Path(sys.executable).with_name("prismeval")),
        *args,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        yield process
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def _cli(settings: Settings, artifact_dir: Path, *args: str) -> tuple[int, str, str]:
    async with _cli_process(settings, artifact_dir, *args) as process:
        stdout, stderr = await asyncio.wait_for(process.communicate(), 20)
        assert process.returncode is not None
        return process.returncode, stdout.decode(), stderr.decode()


async def test_cli(
    engine: AsyncEngine,
    client: AsyncClient,
    integration_settings: Settings,
    tmp_path: Path,
    redis_client: Redis,
    comparison: tuple[UUID, UUID],
) -> None:
    assert await redis_client.ping()
    dataset = await _dataset(engine, "cli:smoke", "toy")
    pending = await _run(engine, dataset, "unrelated")
    agent_config = tmp_path / "agent.json"
    agent_config.write_text('{"mock":{"delay_ms":10}}', encoding="utf-8")
    args = ("--runner", "mock", "--agent-name", "mock-agent", "--agent-version", "v1")
    status, stdout, stderr = await _cli(
        integration_settings,
        tmp_path,
        "run",
        "--dataset",
        "cli:smoke:v1",
        "--name",
        "inline",
        *args,
        "--k",
        "2",
        "--inline-worker",
        "--agent-config",
        f"@{agent_config}",
        "--format",
        "json",
    )
    assert status == 0, stderr
    summary = json.loads(stdout)
    assert summary["is_complete"] and summary["completed_trials"] == summary["total_trials"] == 2
    assert summary["graded_trials"] == 2 and "2/2" in stderr
    other = (await client.get(f"/api/v1/runs/{pending}/summary")).json()
    assert other["status"] == "pending" and other["completed_trials"] == 0
    status, stdout, stderr = await _cli(
        integration_settings,
        tmp_path,
        "run",
        "--dataset",
        str(dataset),
        "--name",
        "enqueue",
        *args,
        "--format",
        "json",
    )
    assert status == 0, stderr
    assert json.loads(stdout)["status"] == "pending"

    baseline, candidate = map(str, comparison)
    status, stdout, stderr = await _cli(
        integration_settings,
        tmp_path,
        "diff",
        baseline,
        candidate,
        "--format",
        "markdown",
    )
    assert status == 0, stderr
    assert "| Case | Status |" in stdout and "| a | regression |" in stdout
    for expected, gate_args in (
        (0, ("--candidate", candidate, "--min-pass-at-1", "0.5")),
        (
            1,
            (
                "--candidate",
                candidate,
                "--baseline",
                baseline,
                "--max-regressions",
                "0",
                "--max-new-safety-violations",
                "0",
            ),
        ),
        (2, ("--candidate", str(pending), "--min-pass-at-1", "0.5")),
        (2, ("--candidate", str(uuid4()), "--min-pass-at-1", "0.5")),
        (2, ("--candidate", candidate)),
    ):
        status, stdout, stderr = await _cli(
            integration_settings,
            tmp_path,
            "gate",
            *gate_args,
            "--format",
            "json",
        )
        assert status == expected, (stdout, stderr)
        if expected != 2:
            assert json.loads(stdout)["passed"] is (expected == 0)
        else:
            assert stderr and not stdout


async def test_cli_wait_polls_when_a_run_event_is_missing(
    engine: AsyncEngine,
    integration_settings: Settings,
    tmp_path: Path,
    redis_client: Redis,
) -> None:
    dataset = await _dataset(engine, "wait", "toy")
    async with _cli_process(
        integration_settings,
        tmp_path,
        "run",
        "--dataset",
        str(dataset),
        "--name",
        "wait",
        "--runner",
        "mock",
        "--agent-name",
        "mock",
        "--agent-version",
        "v1",
        "--wait",
        "--format",
        "json",
    ) as process:
        assert process.stderr is not None
        async with asyncio.timeout(10):
            line = (await process.stderr.readline()).decode()
            run_id, status, progress = line.split()
            assert (status, progress) == ("pending", "0/1")
            channel = f"{integration_settings.redis_key_prefix}:runs:{run_id}:events"
            while (await redis_client.pubsub_numsub(channel))[0][1] == 0:
                await asyncio.sleep(0.02)
            # Commit the terminal state without its Redis event.
            await SchedulerStore(create_session_factory(engine)).cancel_run(UUID(run_id))
            stdout, stderr = await process.communicate()
        assert process.returncode == 0, stderr.decode()
        assert json.loads(stdout)["status"] == "cancelled"
        assert json.loads(stdout)["is_complete"]
        assert b"cancelled 1/1" in stderr
