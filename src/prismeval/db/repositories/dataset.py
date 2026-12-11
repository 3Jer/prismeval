from __future__ import annotations

from collections.abc import Sequence
from typing import NotRequired, TypedDict, Unpack
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import with_expression

from prismeval.errors import ConflictError, NotFoundError

from ..engine import commit_on_success
from ..models import Case, Dataset, JsonObject


class CaseCreateData(TypedDict):
    external_id: str
    title: str
    prompt: str
    input_payload: NotRequired[JsonObject]
    grader_config: NotRequired[JsonObject]
    tags: NotRequired[list[str]]


_CASE_COUNT = (
    select(func.count(Case.id))
    .where(Case.dataset_id == Dataset.id)
    .correlate(Dataset)
    .scalar_subquery()
)


class DatasetRepository:
    """Read dataset and case data and commit writes on the supplied session."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_dataset(
        self,
        *,
        name: str,
        version: str,
        description: str | None = None,
        metadata: JsonObject | None = None,
        cases: Sequence[CaseCreateData] = (),
    ) -> Dataset:
        dataset = Dataset(
            name=name, version=version, description=description, metadata_=metadata or {}
        )
        try:
            async with commit_on_success(self._session):
                self._session.add(dataset)
                await self._session.flush()
                self._session.add_all(Case(dataset_id=dataset.id, **data) for data in cases)
        except IntegrityError as exc:
            if getattr(exc.orig, "sqlstate", None) == "23505":
                raise ConflictError("Dataset version or case external ID already exists") from exc
            raise
        dataset.case_count = len(cases)
        return dataset

    async def _require_dataset(self, dataset_id: UUID) -> None:
        if await self._session.get(Dataset, dataset_id) is None:
            raise NotFoundError(f"Dataset {dataset_id} not found")

    async def get_dataset(self, dataset_id: UUID) -> Dataset:
        statement = (
            select(Dataset)
            .where(Dataset.id == dataset_id)
            .options(with_expression(Dataset.case_count, _CASE_COUNT))
            .execution_options(populate_existing=True)
        )
        dataset = await self._session.scalar(statement)
        if dataset is None:
            raise NotFoundError(f"Dataset {dataset_id} not found")
        return dataset

    async def get_dataset_by_name_version(self, name: str, version: str) -> Dataset:
        statement = (
            select(Dataset)
            .where(Dataset.name == name, Dataset.version == version)
            .options(with_expression(Dataset.case_count, _CASE_COUNT))
            .execution_options(populate_existing=True)
        )
        dataset = await self._session.scalar(statement)
        if dataset is None:
            raise NotFoundError(f"Dataset {name}:{version} not found")
        return dataset

    async def list_datasets(self, limit: int = 50, offset: int = 0) -> tuple[list[Dataset], int]:
        statement = (
            select(Dataset)
            .options(with_expression(Dataset.case_count, _CASE_COUNT))
            .execution_options(populate_existing=True)
            .order_by(Dataset.created_at, Dataset.id)
            .limit(limit)
            .offset(offset)
        )
        total = await self._session.scalar(select(func.count()).select_from(Dataset))
        return list(await self._session.scalars(statement)), total or 0

    async def create_case(self, dataset_id: UUID, **data: Unpack[CaseCreateData]) -> Case:
        return (await self.create_cases_batch(dataset_id, [data]))[0]

    async def create_cases_batch(
        self, dataset_id: UUID, cases: Sequence[CaseCreateData]
    ) -> list[Case]:
        try:
            async with commit_on_success(self._session):
                await self._require_dataset(dataset_id)
                rows = [Case(dataset_id=dataset_id, **data) for data in cases]
                self._session.add_all(rows)
        except IntegrityError as exc:
            sqlstate = getattr(exc.orig, "sqlstate", None)
            if sqlstate == "23505":
                raise ConflictError("Case external ID already exists in this dataset") from exc
            if sqlstate == "23503":
                raise NotFoundError(f"Dataset {dataset_id} not found") from exc
            raise
        return rows

    async def list_cases(
        self, dataset_id: UUID, limit: int = 100, offset: int = 0
    ) -> tuple[list[Case], int]:
        await self._require_dataset(dataset_id)
        statement = select(Case).where(Case.dataset_id == dataset_id)
        total = await self._session.scalar(
            select(func.count()).select_from(Case).where(Case.dataset_id == dataset_id)
        )
        rows = await self._session.scalars(
            statement.order_by(Case.created_at, Case.id).limit(limit).offset(offset)
        )
        return list(rows), total or 0
