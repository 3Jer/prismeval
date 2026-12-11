from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field


@dataclass(frozen=True, slots=True)
class AttemptArtifactKeys:
    execution_json: str
    atif_json: str
    verifier_json: str
    patch_diff: str
    events_jsonl: str
    harbor_result_json: str
    harbor_runtime_json: str

    @classmethod
    def for_attempt(cls, artifact_prefix: str, attempt: int) -> AttemptArtifactKeys:
        prefix = f"{artifact_prefix}/attempt_{attempt}"
        return cls(
            execution_json=f"{prefix}/execution.json",
            atif_json=f"{prefix}/atif.json",
            verifier_json=f"{prefix}/verifier.json",
            patch_diff=f"{prefix}/patch.diff",
            events_jsonl=f"{prefix}/events.jsonl",
            harbor_result_json=f"{prefix}/harbor_result.json",
            harbor_runtime_json=f"{prefix}/harbor_runtime.json",
        )


class VerifierArtifact(BaseModel):
    rewards: dict[str, float | int] | None = None
    primary_reward: float | None = None
    reward_valid: bool = False
    stdout: str | None = None
    stderr: str | None = None


class ExecutionArtifact(BaseModel):
    schema_version: Literal[1] = 1
    runner_type: Literal["harbor", "protocol"]
    run_id: UUID
    trial_id: UUID
    attempt: int
    exit_code: int
    duration_ms: int
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: Decimal = Decimal("0")
    turn_count: int = 0
    output_summary: str | None = None
    artifact_refs: dict[str, str] = Field(default_factory=dict)
    verifier: VerifierArtifact | None = None
    error_type: str | None = None
    error_message: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class RunnerEventRecord(BaseModel):
    schema_version: Literal[1] = 1
    seq: int = Field(ge=1)
    event_type: str
    timestamp: datetime
    turn: int = Field(default=1, ge=0)
    payload: dict[str, Any] = Field(default_factory=dict)
