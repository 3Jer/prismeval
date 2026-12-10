from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, status

from prismeval.db.enums import EvalRunStatus, TrialStatus

from ..deps import RunRepo
from ..schemas.common import Limit, Offset, PaginatedResponse
from ..schemas.eval_run import EvalRunCreate, EvalRunResponse, TrialResponse

router = APIRouter(prefix="/runs", tags=["runs"])


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_run(body: EvalRunCreate, repository: RunRepo) -> EvalRunResponse:
    run = await repository.create_run_with_trials(**body.model_dump())
    return EvalRunResponse.model_validate(run)


@router.get("")
async def list_runs(
    repository: RunRepo,
    dataset_id: UUID | None = None,
    status: EvalRunStatus | None = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> PaginatedResponse[EvalRunResponse]:
    runs, total = await repository.list_runs(dataset_id, status, limit, offset)
    return PaginatedResponse[EvalRunResponse](
        items=[EvalRunResponse.model_validate(run) for run in runs],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{run_id}")
async def get_run(run_id: UUID, repository: RunRepo) -> EvalRunResponse:
    return EvalRunResponse.model_validate(await repository.get_run(run_id))


@router.get("/{run_id}/trials")
async def list_trials(
    run_id: UUID,
    repository: RunRepo,
    status: TrialStatus | None = None,
    case_id: UUID | None = None,
    limit: Limit = 100,
    offset: Offset = 0,
) -> PaginatedResponse[TrialResponse]:
    trials, total = await repository.list_trials(run_id, status, case_id, limit, offset)
    return PaginatedResponse[TrialResponse](
        items=[TrialResponse.model_validate(trial) for trial in trials],
        total=total,
        limit=limit,
        offset=offset,
    )
