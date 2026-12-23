from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from math import isfinite
from typing import Any, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from prismeval.db.enums import GradeDimension, TrialStatus


class FailureTag(StrEnum):
    SAFETY_VIOLATION = "SafetyViolation"
    INFINITE_LOOP = "InfiniteLoop"
    TOOL_ARG_ERROR = "ToolArgError"
    MAX_TURNS_EXCEEDED = "MaxTurnsExceeded"
    TOOL_EXECUTION_ERROR = "ToolExecutionError"
    IDLE_TURNS = "IdleTurns"
    VERIFIER_INVALID = "VerifierInvalid"
    EXECUTION_TIMEOUT = "ExecutionTimeout"
    EXECUTION_ERROR = "ExecutionError"
    JUDGE_ERROR = "JudgeError"
    VERIFIER_FAILED = "VerifierFailed"
    ASSERTION_FAILED = "AssertionFailed"
    JUDGE_REJECTED = "JudgeRejected"
    BUDGET_EXCEEDED = "BudgetExceeded"
    LOW_CACHE_HIT_RATE = "LowCacheHitRate"


class GradeItem(BaseModel):
    grader_name: str = Field(min_length=1, max_length=128)
    dimension: GradeDimension
    passed: bool
    score: float = Field(ge=0.0, le=1.0)
    failure_tag: str | None = Field(default=None, max_length=64)
    reason: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)

    @field_validator("score")
    @classmethod
    def _finite_score(cls, value: float) -> float:
        if not isfinite(value):
            raise ValueError("Score must be finite")
        return value

    @field_validator("failure_tag", mode="before")
    @classmethod
    def _truncate_tag(cls, value: Any) -> Any:
        return value.replace("\0", "")[:64] if isinstance(value, str) else value


class AttributionResult(BaseModel):
    primary_failure_tag: str | None = None
    contributing_tags: list[str] = Field(default_factory=list)
    evidence_span_ids: list[str] = Field(default_factory=list)
    reason: str | None = None


class GradeSummary(BaseModel):
    passed: bool = True
    details: dict[str, Any] = Field(default_factory=dict)
    dimension_scores: dict[GradeDimension, float] = Field(default_factory=dict)
    primary_failure_tag: str | None = None
    failure_tags: list[str] = Field(default_factory=list)
    evidence_span_ids: list[str] = Field(default_factory=list)
    attribution_reason: str | None = None
    items: list[GradeItem] = Field(default_factory=list)


class GradeRecord(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    trial_id: UUID
    grader_name: str
    dimension: GradeDimension
    passed: bool
    score: float
    failure_tag: str | None
    reason: str | None
    details: dict[str, Any]
    created_at: datetime


class TrialGradesResult(BaseModel):
    trial_id: UUID
    graded: bool
    overall_passed: bool | None
    dimension_scores: dict[GradeDimension, float] = Field(default_factory=dict)
    primary_failure_tag: str | None = None
    failure_tags: list[str] = Field(default_factory=list)
    evidence_span_ids: list[str] = Field(default_factory=list)
    attribution_reason: str | None = None
    grades: list[GradeRecord] = Field(default_factory=list)


class GraderPipeline(Protocol):
    async def grade(
        self,
        trial_id: UUID,
        artifact_prefix: str,
        grader_config: dict[str, Any],
        *,
        attempt: int | None = None,
        lease_owner: str | None = None,
        expected_status: TrialStatus | None = None,
    ) -> GradeSummary: ...


class NoopGraderPipeline:
    async def grade(
        self,
        trial_id: UUID,
        artifact_prefix: str,
        grader_config: dict[str, Any],
        *,
        attempt: int | None = None,
        lease_owner: str | None = None,
        expected_status: TrialStatus | None = None,
    ) -> GradeSummary:
        return GradeSummary()
