from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from prismeval.errors import FatalExecutionError, RetryableExecutionError, RunnerNotFoundError
from prismeval.runner.base import TrialExecutionRequest
from prismeval.runner.mock_runner import MockRunner
from prismeval.runner.registry import RunnerRegistry
from prismeval.storage.local import LocalArtifactStore


@pytest.fixture
def request_data() -> TrialExecutionRequest:
    return TrialExecutionRequest(
        run_id=uuid4(),
        trial_id=uuid4(),
        case_id=uuid4(),
        case_external_id="case-1",
        sample_index=0,
        attempt=1,
        prompt="Solve the case",
        agent_name="mock",
        agent_version="v1",
        agent_config={"mock": {"delay_ms": 0, "input_tokens": 500, "fail_attempts": 1}},
        input_payload={"mock": {"delay_ms": 25, "input_tokens": 200}},
        artifact_prefix="trial",
        timeout_seconds=1,
    )


async def test_retry_delay_and_artifact(
    request_data: TrialExecutionRequest, tmp_path: Path
) -> None:
    runner = MockRunner()
    store = LocalArtifactStore(tmp_path)
    with pytest.raises(RetryableExecutionError):
        await runner.run(request_data, store)
    loop = asyncio.get_running_loop()
    start = loop.time()
    result = await runner.run(request_data.model_copy(update={"attempt": 2}), store)
    assert loop.time() - start >= 0.025
    assert result.input_tokens == 200
    assert result.cost_usd == Decimal("0.001000")
    assert await store.exists("trial/mock_attempt_2.json")
    assert not await store.exists("trial/mock_attempt_1.json")


async def test_fatal_error(request_data: TrialExecutionRequest, tmp_path: Path) -> None:
    runner = MockRunner()
    request_data.input_payload["mock"]["fatal_error"] = True
    with pytest.raises(FatalExecutionError):
        await runner.run(request_data, LocalArtifactStore(tmp_path))


async def test_hang_is_cancellable(request_data: TrialExecutionRequest, tmp_path: Path) -> None:
    request_data.input_payload["mock"].update({"hang": True, "fail_attempts": 0})
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await MockRunner().run(request_data, LocalArtifactStore(tmp_path))


def test_registry() -> None:
    registry = RunnerRegistry()
    with pytest.raises(RunnerNotFoundError):
        registry.get("missing")
    runner = MockRunner(requires_sandbox=True)
    registry.register("mock", runner)
    assert registry.get("mock") is runner
    assert runner.requires_sandbox
    assert registry.registered_types() == ["mock"]
