from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from pydantic import BaseModel, Field


class GradeSummary(BaseModel):
    passed: bool = True
    details: dict[str, Any] = Field(default_factory=dict)


class GraderPipeline(Protocol):
    async def grade(
        self, trial_id: UUID, artifact_prefix: str, grader_config: dict[str, Any]
    ) -> GradeSummary: ...


class NoopGraderPipeline:
    async def grade(
        self, trial_id: UUID, artifact_prefix: str, grader_config: dict[str, Any]
    ) -> GradeSummary:
        return GradeSummary()
