from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter

from prismeval.db.enums import SpanType

from ..deps import RunRepo, TraceQuery
from ..schemas.eval_run import TrialResponse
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
