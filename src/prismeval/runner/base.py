from __future__ import annotations

from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID

from pydantic import BaseModel, Field

from prismeval.storage.base import ArtifactStore


class TrialExecutionRequest(BaseModel):
    run_id: UUID
    trial_id: UUID
    case_id: UUID
    case_external_id: str
    sample_index: int
    attempt: int
    prompt: str
    input_payload: dict[str, Any] = Field(default_factory=dict)
    agent_name: str
    agent_version: str
    agent_config: dict[str, Any] = Field(default_factory=dict)
    artifact_prefix: str
    timeout_seconds: int


class RunnerResult(BaseModel):
    exit_code: int = 0
    duration_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: Decimal = Decimal("0")
    turn_count: int = 1
    output_summary: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class AgentRunner(Protocol):
    @property
    def requires_sandbox(self) -> bool: ...

    async def run(
        self, request: TrialExecutionRequest, artifact_store: ArtifactStore
    ) -> RunnerResult: ...

    async def cleanup(
        self, trial_id: UUID, artifact_prefix: str, *, attempt: int | None = None
    ) -> None: ...


class RunnerLookup(Protocol):
    def get(self, runner_type: str) -> AgentRunner: ...
