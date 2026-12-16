from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from prismeval.analytics.schemas import PassMode
from prismeval.grader.pairwise import PairwiseDiffReport

from ..deps import Analytics, PairwiseJudge
from ..schemas.analytics import (
    GateEvaluateRequest,
    GateResultResponse,
    PairwiseDiffRequest,
    RunDiffResponse,
)

router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.get("/diff", response_model=RunDiffResponse)
async def get_run_diff(
    baseline_run_id: UUID,
    candidate_run_id: UUID,
    service: Analytics,
    pass_mode: PassMode = PassMode.OVERALL,
    bootstrap_samples: Annotated[int, Query(ge=100, le=20000)] = 2000,
    confidence: Annotated[float, Query(gt=0.5, lt=1.0)] = 0.95,
    seed: int = 42,
) -> RunDiffResponse:
    report = await service.get_run_diff(
        baseline_run_id,
        candidate_run_id,
        pass_mode,
        bootstrap_samples=bootstrap_samples,
        confidence=confidence,
        seed=seed,
    )
    return RunDiffResponse.model_validate(report, from_attributes=True)


@router.post("/gate", response_model=GateResultResponse)
async def evaluate_gate(body: GateEvaluateRequest, service: Analytics) -> GateResultResponse:
    result = await service.evaluate_gate(
        body.candidate_run_id,
        body.rules,
        baseline_run_id=body.baseline_run_id,
        pass_mode=body.pass_mode,
        bootstrap_samples=body.bootstrap_samples,
        confidence=body.confidence,
        seed=body.seed,
    )
    return GateResultResponse.model_validate(result, from_attributes=True)


pairwise_router = APIRouter(prefix="/analytics", tags=["analytics"])


@pairwise_router.post("/pairwise-diff")
async def pairwise_diff(
    body: PairwiseDiffRequest, service: Analytics, judge: PairwiseJudge
) -> PairwiseDiffReport:
    return await service.pairwise_diff(judge, **body.model_dump())
