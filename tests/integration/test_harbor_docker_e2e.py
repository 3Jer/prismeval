from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from uuid import UUID

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from prismeval.config import Settings
from prismeval.db.engine import create_session_factory
from prismeval.db.enums import TrialStatus
from prismeval.db.models import Trial
from prismeval.runner.artifacts import AttemptArtifactKeys, ExecutionArtifact, VerifierArtifact
from prismeval.runner.harbor_runner import HarborRunner
from prismeval.runner.registry import RunnerRegistry
from prismeval.scheduler.events import RunEventBus
from prismeval.scheduler.fsm import TERMINAL_TRIAL_STATUSES
from prismeval.scheduler.store import SchedulerStore
from prismeval.scheduler.worker import WorkerPool
from prismeval.storage.local import LocalArtifactStore

pytestmark = [pytest.mark.integration, pytest.mark.docker]

_SMOKE = Path(__file__).resolve().parents[2] / "benchmarks" / "smoke"
_PROJECT_LABEL = "com.docker.compose.project"
_TREEJCODE_STUB = '''#!/usr/bin/env python3
import argparse
import json
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("command", choices=["run"])
parser.add_argument("--prompt-file", type=Path, required=True)
parser.add_argument("--output-jsonl", type=Path, required=True)
parser.add_argument("--cwd", type=Path, required=True)
args = parser.parse_args()
assert "multiply" in args.prompt_file.read_text()
calculator = args.cwd / "calculator.py"
contents = calculator.read_text().replace("left + right", "left * right")
calculator.write_text(contents.replace("    return left / right", """    if right == 0:
        return None
    return left / right"""))
events = [
    {"type": "turn_start", "turn": 1},
    {"type": "llm_response", "turn": 1, "model": "stub", "message": "Update calculator",
     "tool_calls": [{"id": "edit-1", "name": "edit", "arguments": {"file": "calculator.py"}}],
     "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_tokens": 2}},
    {"type": "tool_result", "turn": 1, "tool_call_id": "edit-1", "tool_name": "edit",
     "content": "Updated calculator", "is_error": False},
    {"type": "turn_start", "turn": 2},
    {"type": "llm_response", "turn": 2, "model": "stub", "message": "Fixed the calculator",
     "usage": {"input_tokens": 5, "output_tokens": 2}},
    {"type": "final", "message": "Fixed the calculator"},
]
with args.output_jsonl.open("w") as destination:
    for event in events:
        print(json.dumps(event), file=destination)
'''


async def _docker(*args: str) -> str:
    process = await asyncio.create_subprocess_exec(
        "docker", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    async with asyncio.timeout(20):
        stdout, stderr = await process.communicate()
    assert process.returncode == 0, stderr.decode(errors="replace")
    return stdout.decode()


@pytest.fixture
async def watch_docker_projects(engine: AsyncEngine) -> AsyncIterator[Callable[[UUID], None]]:
    runs: list[UUID] = []
    await _docker("info", "--format", "{{.ServerVersion}}")
    yield runs.append
    async with create_session_factory(engine)() as session:
        trial_ids = await session.scalars(select(Trial.id).where(Trial.run_id.in_(runs)))
        prefixes = tuple(f"pe-{trial_id.hex[:16]}-" for trial_id in trial_ids)
    resource_labels = f'{{{{.Label "{_PROJECT_LABEL}"}}}}'
    for resource_command in [("ps", "-a"), ("network", "ls")]:
        projects = await _docker(
            *resource_command, "--filter", f"label={_PROJECT_LABEL}", "--format", resource_labels
        )
        assert not [name for name in projects.splitlines() if name.startswith(prefixes)]


async def _create_dataset(client: AsyncClient) -> tuple[str, dict[str, str]]:
    response = await client.post("/api/v1/datasets", json={"name": "Harbor smoke", "version": "v1"})
    assert response.status_code == 201, response.text
    dataset_id = response.json()["id"]
    cases = {}
    for task in sorted(_SMOKE.iterdir()):
        if not (task / "task.toml").is_file():
            continue
        response = await client.post(
            f"/api/v1/datasets/{dataset_id}/cases",
            json={
                "external_id": task.name,
                "title": task.name,
                "prompt": (task / "instruction.md").read_text(),
                "input_payload": {"harbor": {"task_path": str(task)}},
            },
        )
        assert response.status_code == 201, response.text
        cases[task.name] = response.json()["id"]
    assert len(cases) == 3
    return dataset_id, cases


@pytest.fixture
async def harbor_worker(
    engine: AsyncEngine, redis_client: Redis, integration_settings: Settings, tmp_path: Path
) -> AsyncIterator[LocalArtifactStore]:
    settings = integration_settings.model_copy(
        update={
            "worker_concurrency": 3,
            "sandbox_concurrency": 2,
            "worker_poll_interval_seconds": 0.1,
        }
    )
    registry = RunnerRegistry()
    registry.register("harbor", HarborRunner(settings=settings, work_dir=tmp_path / "work"))
    artifacts = LocalArtifactStore(tmp_path / "artifacts")
    pool = WorkerPool(
        settings,
        SchedulerStore(create_session_factory(engine)),
        registry,
        artifacts,
        RunEventBus(redis_client, settings.redis_key_prefix),
    )
    stop = asyncio.Event()
    async with asyncio.TaskGroup() as group:
        group.create_task(pool.run_forever(stop))
        try:
            yield artifacts
        finally:
            stop.set()


async def _run_and_wait(
    client: AsyncClient,
    engine: AsyncEngine,
    watch_run: Callable[[UUID], None],
    *,
    dataset_id: str,
    agent: str,
    case_id: str | None = None,
    harbor: dict[str, object] | None = None,
) -> list[Trial]:
    response = await client.post(
        "/api/v1/runs",
        json={
            "name": f"Harbor smoke {agent}",
            "dataset_id": dataset_id,
            "runner_type": "harbor",
            "agent_name": agent,
            "agent_version": "smoke-v1",
            "agent_config": {"harbor": harbor or {}},
            "case_ids": [case_id] if case_id else None,
            "max_attempts": 1,
            "timeout_seconds": 360,
        },
    )
    assert response.status_code == 201, response.text
    run_id = UUID(response.json()["id"])
    watch_run(run_id)
    session_factory = create_session_factory(engine)
    async with asyncio.timeout(380):
        while True:
            async with session_factory() as session:
                trials = list(await session.scalars(select(Trial).where(Trial.run_id == run_id)))
            if trials and all(trial.status in TERMINAL_TRIAL_STATUSES for trial in trials):
                return trials
            await asyncio.sleep(0.1)


async def _assert_reward(
    artifacts: LocalArtifactStore, trial: Trial, expected: float
) -> AttemptArtifactKeys:
    assert trial.status is TrialStatus.SUCCEEDED, (trial.error_type, trial.error_message)
    keys = AttemptArtifactKeys.for_attempt(trial.artifact_prefix, trial.attempt)
    verifier = VerifierArtifact.model_validate(await artifacts.get_json(keys.verifier_json))
    assert verifier.primary_reward == expected
    assert verifier.reward_valid is True
    return keys


async def test_harbor_smoke_trials(
    client: AsyncClient,
    engine: AsyncEngine,
    watch_docker_projects: Callable[[UUID], None],
    harbor_worker: LocalArtifactStore,
    tmp_path: Path,
) -> None:
    dataset_id, cases = await _create_dataset(client)
    oracle = await _run_and_wait(
        client, engine, watch_docker_projects, dataset_id=dataset_id, agent="oracle"
    )
    assert len(oracle) == 3
    for trial in oracle:
        keys = await _assert_reward(harbor_worker, trial, 1.0)
        assert b"diff --git" in await harbor_worker.get_bytes(keys.patch_diff)

    calculator_id = cases["fix-calculator"]
    [nop] = await _run_and_wait(
        client,
        engine,
        watch_docker_projects,
        dataset_id=dataset_id,
        agent="nop",
        case_id=calculator_id,
    )
    await _assert_reward(harbor_worker, nop, 0.0)

    stub = tmp_path / "treejcode-stub"
    stub.write_text(_TREEJCODE_STUB, encoding="utf-8")
    [treejcode] = await _run_and_wait(
        client,
        engine,
        watch_docker_projects,
        dataset_id=dataset_id,
        agent="treejcode",
        case_id=calculator_id,
        harbor={"agent": {"kwargs": {"upload_cli_path": str(stub)}}},
    )
    keys = await _assert_reward(harbor_worker, treejcode, 1.0)
    atif = await harbor_worker.get_json(keys.atif_json)
    assert atif["schema_version"] == "ATIF-v1.8"
    assert atif["steps"][1]["observation"]["results"][0]["source_call_id"] == "edit-1"
    assert atif["final_metrics"]["total_prompt_tokens"] == 15
    assert b"diff --git" in await harbor_worker.get_bytes(keys.patch_diff)
    assert len(await harbor_worker.read_jsonl(keys.events_jsonl)) == 6


async def test_harbor_agent_timeout_cleans_resources(
    client: AsyncClient,
    engine: AsyncEngine,
    watch_docker_projects: Callable[[UUID], None],
    harbor_worker: LocalArtifactStore,
) -> None:
    dataset_id, cases = await _create_dataset(client)
    [trial] = await _run_and_wait(
        client,
        engine,
        watch_docker_projects,
        dataset_id=dataset_id,
        agent="treejcode",
        case_id=cases["fix-calculator"],
        harbor={
            "agent": {"override_timeout_sec": 0.2, "kwargs": {"command_template": "sleep 120"}}
        },
    )
    assert trial.status is TrialStatus.TIMEOUT, (trial.error_type, trial.error_message)
    keys = AttemptArtifactKeys.for_attempt(trial.artifact_prefix, trial.attempt)
    execution = ExecutionArtifact.model_validate(await harbor_worker.get_json(keys.execution_json))
    assert execution.error_type == "AgentTimeoutError"
