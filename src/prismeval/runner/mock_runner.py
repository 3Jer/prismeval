from __future__ import annotations

import asyncio
from collections.abc import Mapping
from decimal import Decimal
from time import perf_counter
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError

from prismeval.errors import FatalExecutionError, RetryableExecutionError
from prismeval.storage.base import ArtifactStore

from .base import RunnerResult, TrialExecutionRequest


class _MockConfig(BaseModel):
    delay_ms: int = Field(default=50, ge=0)
    fail_attempts: int = Field(default=0, ge=0)
    fatal_error: bool = False
    hang: bool = False
    exit_code: int = 0
    input_tokens: int = Field(default=100, ge=0)
    output_tokens: int = Field(default=50, ge=0)
    cache_read_tokens: int = Field(default=0, ge=0)
    cost_usd: Decimal = Field(default=Decimal("0.001000"), ge=0)
    turn_count: int = Field(default=1, ge=0)
    write_artifact: bool = True


class MockRunner:
    def __init__(self, *, requires_sandbox: bool = False) -> None:
        self.requires_sandbox = requires_sandbox

    async def run(
        self, request: TrialExecutionRequest, artifact_store: ArtifactStore
    ) -> RunnerResult:
        agent_config = request.agent_config.get("mock", {})
        case_config = request.input_payload.get("mock", {})
        if not isinstance(agent_config, Mapping) or not isinstance(case_config, Mapping):
            raise FatalExecutionError("Mock configuration must be an object")
        try:
            config = _MockConfig.model_validate({**agent_config, **case_config})
        except ValidationError as exc:
            raise FatalExecutionError("Invalid MockRunner configuration") from exc

        start = perf_counter()
        await asyncio.sleep(config.delay_ms / 1000)
        if config.fatal_error:
            raise FatalExecutionError("MockRunner configured to fail")
        if request.attempt <= config.fail_attempts:
            raise RetryableExecutionError(f"MockRunner failed on attempt {request.attempt}")
        if config.hang:
            await asyncio.Event().wait()

        result = RunnerResult(
            exit_code=config.exit_code,
            duration_ms=int((perf_counter() - start) * 1000),
            input_tokens=config.input_tokens,
            output_tokens=config.output_tokens,
            cache_read_tokens=config.cache_read_tokens,
            cost_usd=config.cost_usd,
            turn_count=config.turn_count,
            output_summary="Mock execution finished",
        )
        if config.write_artifact:
            await artifact_store.put_json(
                f"{request.artifact_prefix}/mock_attempt_{request.attempt}.json",
                {
                    "trial_id": str(request.trial_id),
                    "attempt": request.attempt,
                    "result": result.model_dump(mode="json"),
                },
            )
        return result

    async def cleanup(
        self, trial_id: UUID, artifact_prefix: str, *, attempt: int | None = None
    ) -> None:
        return None
