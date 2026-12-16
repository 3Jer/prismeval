from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter

from prismeval.analytics.badcases import PromoteBadcaseRequest, PromoteBadcaseResponse
from prismeval.db.enums import SpanType

from ..deps import Badcases, GradeQuery, GraderPipelineDep, RunRepo, TraceQuery
from ..schemas.eval_run import TrialResponse
from ..schemas.grade import TrialGradesResponse, TrialRegradeRequest
from ..schemas.trace import SpanPayloadResponse, TrialTraceResponse

router = APIRouter(prefix="/trials", tags=["trials"])


@router.get("/{trial_id}", response_model=TrialResponse)
async def get_trial(trial_id: UUID, repo: RunRepo) -> TrialResponse:
    return TrialResponse.model_validate(await repo.get_trial(trial_id))


@router.get("/{trial_id}/trace", response_model=TrialTraceResponse)
async def get_trial_trace(
    trial_id: UUID,
    query: TraceQuery,
    view: Literal["tree", "flat"] = "tree",
    span_type: SpanType | None = None,
) -> TrialTraceResponse:
    tree = await query.get_trial_trace(trial_id, view=view, span_type=span_type)
    return TrialTraceResponse.model_validate(tree, from_attributes=True)


@router.get("/{trial_id}/spans/{span_id}/payload", response_model=SpanPayloadResponse)
async def get_span_payload(trial_id: UUID, span_id: str, query: TraceQuery) -> SpanPayloadResponse:
    result = await query.get_span_payload(trial_id, span_id)
    return SpanPayloadResponse.model_validate(result, from_attributes=True)


@router.get("/{trial_id}/grades", response_model=TrialGradesResponse)
async def get_trial_grades(trial_id: UUID, query: GradeQuery) -> TrialGradesResponse:
    return TrialGradesResponse.model_validate(
        await query.get_trial_grades(trial_id),
        from_attributes=True,
    )


@router.post("/{trial_id}/regrade", response_model=TrialGradesResponse)
async def regrade_trial(
    trial_id: UUID,
    pipeline: GraderPipelineDep,
    request: TrialRegradeRequest | None = None,
) -> TrialGradesResponse:
    result = await pipeline.regrade_trial(
        trial_id,
        grader_config_override=request.grader_config if request else None,
    )
    return TrialGradesResponse.model_validate(result, from_attributes=True)


promotion_router = APIRouter(prefix="/trials", tags=["trials"])


@promotion_router.post("/{trial_id}/promote-badcase")
async def promote_badcase(
    trial_id: UUID, body: PromoteBadcaseRequest, service: Badcases
) -> PromoteBadcaseResponse:
    return await service.promote(trial_id, body)
