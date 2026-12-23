from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, JsonValue, model_validator

from prismeval.db.enums import EvalRunStatus, RunnerType, TrialStatus
from prismeval.errors import FatalExecutionError, ValidationError
from prismeval.runner.harbor_runner import validate_agent_config

from .common import ORMResponse
from .dataset import Name128, Name256, Version

PositiveInt = Annotated[int, Field(ge=1, le=2**31 - 1)]


class EvalRunCreate(BaseModel):
    name: Name256
    dataset_id: UUID
    runner_type: RunnerType
    agent_name: Name128
    agent_version: Version
    agent_config: dict[str, JsonValue] = Field(default_factory=dict)
    k: PositiveInt = 1
    max_attempts: PositiveInt = 3
    timeout_seconds: PositiveInt = 300
    case_ids: list[UUID] | None = None
    metadata: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_snapshot(self) -> EvalRunCreate:
        if self.runner_type == RunnerType.HARBOR:
            try:
                validate_agent_config(self.agent_config)
            except FatalExecutionError as exc:
                raise ValidationError(str(exc)) from None
        return self


class EvalRunResponse(ORMResponse):
    id: UUID
    name: str
    dataset_id: UUID
    status: EvalRunStatus
    runner_type: RunnerType
    agent_name: str
    agent_version: str
    agent_config: dict[str, JsonValue]
    k: int
    max_attempts: int
    timeout_seconds: int
    total_trials: int
    metadata: dict[str, JsonValue] = Field(validation_alias="metadata_")
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class TrialResponse(ORMResponse):
    id: UUID
    run_id: UUID
    case_id: UUID
    sample_index: int
    status: TrialStatus
    attempt: int
    max_attempts: int
    lease_owner: str | None
    lease_expires_at: datetime | None
    last_heartbeat_at: datetime | None
    artifact_prefix: str
    exit_code: int | None
    error_type: str | None
    error_message: str | None
    duration_ms: int | None
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cost_usd: Decimal
    turn_count: int
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime


class EvalRunCancelResponse(BaseModel):
    run: EvalRunResponse
    cancelled_pending_trials: int


class EvalRunDeleteResponse(BaseModel):
    run_id: UUID
    run_name: str
    status: EvalRunStatus
    deleted_trials: int
    deleted_artifact_files: int


class RunProgressResponse(ORMResponse):
    run_id: UUID
    status: EvalRunStatus
    total_trials: int
    counts: dict[TrialStatus, int]
    started_at: datetime | None
    completed_at: datetime | None
    updated_at: datetime
