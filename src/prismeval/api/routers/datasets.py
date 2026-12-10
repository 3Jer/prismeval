from __future__ import annotations

from typing import cast
from uuid import UUID

from fastapi import APIRouter, status

from prismeval.db.repositories import CaseCreateData

from ..deps import DatasetRepo
from ..schemas.common import Limit, Offset, PaginatedResponse
from ..schemas.dataset import (
    CaseBatchCreate,
    CaseBatchResponse,
    CaseCreate,
    CaseResponse,
    DatasetCreate,
    DatasetResponse,
)

router = APIRouter(prefix="/datasets", tags=["datasets"])


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_dataset(body: DatasetCreate, repository: DatasetRepo) -> DatasetResponse:
    dataset = await repository.create_dataset(
        name=body.name,
        version=body.version,
        description=body.description,
        metadata=body.metadata,
        cases=[cast(CaseCreateData, case.model_dump()) for case in body.cases],
    )
    return DatasetResponse.model_validate(dataset)


@router.get("")
async def list_datasets(
    repository: DatasetRepo, limit: Limit = 50, offset: Offset = 0
) -> PaginatedResponse[DatasetResponse]:
    rows, total = await repository.list_datasets(limit, offset)
    return PaginatedResponse[DatasetResponse](
        items=[DatasetResponse.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{dataset_id}")
async def get_dataset(dataset_id: UUID, repository: DatasetRepo) -> DatasetResponse:
    return DatasetResponse.model_validate(await repository.get_dataset(dataset_id))


@router.post("/{dataset_id}/cases", status_code=status.HTTP_201_CREATED)
async def create_case(dataset_id: UUID, body: CaseCreate, repository: DatasetRepo) -> CaseResponse:
    case = await repository.create_case(dataset_id, **cast(CaseCreateData, body.model_dump()))
    return CaseResponse.model_validate(case)


@router.post("/{dataset_id}/cases/batch", status_code=status.HTTP_201_CREATED)
async def create_cases_batch(
    dataset_id: UUID, body: CaseBatchCreate, repository: DatasetRepo
) -> CaseBatchResponse:
    cases = await repository.create_cases_batch(
        dataset_id, [cast(CaseCreateData, case.model_dump()) for case in body.cases]
    )
    return CaseBatchResponse(
        items=[CaseResponse.model_validate(case) for case in cases], created=len(cases)
    )


@router.get("/{dataset_id}/cases")
async def list_cases(
    dataset_id: UUID, repository: DatasetRepo, limit: Limit = 100, offset: Offset = 0
) -> PaginatedResponse[CaseResponse]:
    cases, total = await repository.list_cases(dataset_id, limit, offset)
    return PaginatedResponse[CaseResponse](
        items=[CaseResponse.model_validate(case) for case in cases],
        total=total,
        limit=limit,
        offset=offset,
    )
