from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, Field

from prismeval.analytics.schemas import GateConfig, GateResult, PassMode, RunDiffReport, RunSummary


class RunSummaryResponse(RunSummary):
    pass


class RunDiffResponse(RunDiffReport):
    pass


class GateResultResponse(GateResult):
    pass


class GateEvaluateRequest(BaseModel):
    candidate_run_id: UUID
    baseline_run_id: UUID | None = None
    pass_mode: PassMode = PassMode.OVERALL
    bootstrap_samples: int = Field(default=2000, ge=100, le=20000)
    confidence: float = Field(default=0.95, gt=0.5, lt=1.0)
    seed: int = 42
    rules: GateConfig


class PairwiseDiffRequest(BaseModel):
    baseline_run_id: UUID
    candidate_run_id: UUID
    rubric: str = Field(min_length=1)
    model: str | None = Field(default=None, min_length=1)
    concurrency: int = Field(default=4, ge=1)
