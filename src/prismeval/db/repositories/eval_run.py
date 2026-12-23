from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import batched
from typing import TypedDict
from uuid import UUID, uuid4

from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from prismeval.errors import ConflictError, NotFoundError, ValidationError

from ..engine import commit_on_success
from ..enums import EvalRunStatus, RunnerType, TrialStatus
from ..models import Case, Dataset, EvalRun, JsonObject, Trial

_MAX_INT32 = 2**31 - 1
_ACTIVE_RUN_STATUSES = (EvalRunStatus.PENDING, EvalRunStatus.RUNNING)
_ACTIVE_TRIAL_STATUSES = (TrialStatus.PENDING, TrialStatus.RUNNING, TrialStatus.GRADING)


@dataclass(frozen=True, slots=True)
class DeletedRunRecord:
    run_id: UUID
    run_name: str
    status: EvalRunStatus
    deleted_trials: int
    artifact_prefixes: tuple[str, ...]


class _NewTrial(TypedDict):
    id: UUID
    run_id: UUID
    case_id: UUID
    sample_index: int
    status: TrialStatus
    attempt: int
    max_attempts: int
    artifact_prefix: str


class EvalRunRepository:
    """Read evaluation data and commit run creation on the supplied session."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_run_with_trials(
        self,
        *,
        name: str,
        dataset_id: UUID,
        runner_type: RunnerType,
        agent_name: str,
        agent_version: str,
        agent_config: JsonObject | None = None,
        k: int = 1,
        max_attempts: int = 3,
        timeout_seconds: int = 300,
        case_ids: Sequence[UUID] | None = None,
        metadata: JsonObject | None = None,
    ) -> EvalRun:
        async with commit_on_success(self._session):
            selected_ids = await self._select_case_ids(dataset_id, case_ids)
            total_trials = len(selected_ids) * k
            if not all(
                1 <= value <= _MAX_INT32
                for value in (k, max_attempts, timeout_seconds, total_trials)
            ):
                raise ValidationError("Trial count and run limits must be positive 32-bit integers")

            run = EvalRun(
                name=name,
                dataset_id=dataset_id,
                status=EvalRunStatus.PENDING,
                runner_type=runner_type,
                agent_name=agent_name,
                agent_version=agent_version,
                agent_config=agent_config or {},
                k=k,
                max_attempts=max_attempts,
                timeout_seconds=timeout_seconds,
                total_trials=total_trials,
                metadata_=metadata or {},
            )
            self._session.add(run)
            await self._session.flush()
            for rows in batched(self._new_trials(run, selected_ids), 1000):
                await self._session.execute(insert(Trial), list(rows))
        return run

    async def _select_case_ids(
        self, dataset_id: UUID, case_ids: Sequence[UUID] | None
    ) -> list[UUID]:
        if await self._session.get(Dataset, dataset_id) is None:
            raise NotFoundError(f"Dataset {dataset_id} not found")
        requested = set(case_ids) if case_ids is not None else None
        if requested is None:
            statement = select(Case.id).where(Case.dataset_id == dataset_id)
            selected = list(
                await self._session.scalars(statement.order_by(Case.created_at, Case.id))
            )
        else:
            matches = []
            for chunk in batched(requested, 1000):
                rows = await self._session.execute(
                    select(Case.id, Case.created_at).where(
                        Case.dataset_id == dataset_id, Case.id.in_(chunk)
                    )
                )
                matches.extend(rows)
            matches.sort(key=lambda row: (row.created_at, row.id))
            selected = [row.id for row in matches]
        if requested is not None and len(selected) != len(requested):
            raise ValidationError("All case IDs must exist and belong to the selected dataset")
        if not selected:
            raise ValidationError("An evaluation run requires at least one case")
        return selected

    @staticmethod
    def _new_trials(run: EvalRun, case_ids: Sequence[UUID]) -> Iterator[_NewTrial]:
        for case_id in case_ids:
            for sample_index in range(run.k):
                trial_id = uuid4()
                yield {
                    "id": trial_id,
                    "run_id": run.id,
                    "case_id": case_id,
                    "sample_index": sample_index,
                    "status": TrialStatus.PENDING,
                    "attempt": 0,
                    "max_attempts": run.max_attempts,
                    "artifact_prefix": f"runs/{run.id}/trials/{trial_id}",
                }

    async def get_run(self, run_id: UUID) -> EvalRun:
        run = await self._session.get(EvalRun, run_id)
        if run is None:
            raise NotFoundError(f"Run {run_id} not found")
        return run

    async def get_trial(self, trial_id: UUID) -> Trial:
        trial = await self._session.get(Trial, trial_id)
        if trial is None:
            raise NotFoundError(f"Trial {trial_id} not found")
        return trial

    async def list_runs(
        self,
        dataset_id: UUID | None = None,
        status: EvalRunStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[EvalRun], int]:
        filters = []
        if dataset_id is not None:
            filters.append(EvalRun.dataset_id == dataset_id)
        if status is not None:
            filters.append(EvalRun.status == status)
        total = await self._session.scalar(
            select(func.count()).select_from(EvalRun).where(*filters)
        )
        rows = await self._session.scalars(
            select(EvalRun)
            .where(*filters)
            .order_by(EvalRun.created_at, EvalRun.id)
            .limit(limit)
            .offset(offset)
        )
        return list(rows), total or 0

    async def list_trials(
        self,
        run_id: UUID,
        status: TrialStatus | None = None,
        case_id: UUID | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[Trial], int]:
        await self.get_run(run_id)
        filters = [Trial.run_id == run_id]
        if status is not None:
            filters.append(Trial.status == status)
        if case_id is not None:
            filters.append(Trial.case_id == case_id)
        total = await self._session.scalar(select(func.count()).select_from(Trial).where(*filters))
        rows = await self._session.scalars(
            select(Trial)
            .where(*filters)
            .order_by(Trial.created_at, Trial.id)
            .limit(limit)
            .offset(offset)
        )
        return list(rows), total or 0

    async def delete_run(self, run_id: UUID) -> DeletedRunRecord:
        async with commit_on_success(self._session):
            run = await self._session.scalar(
                select(EvalRun).where(EvalRun.id == run_id).with_for_update()
            )
            if run is None:
                raise NotFoundError(f"Run {run_id} not found")
            if run.status in _ACTIVE_RUN_STATUSES:
                raise ConflictError(
                    f"Cannot delete active run {run_id} while status is {run.status.value}"
                )
            active_trials = await self._session.scalar(
                select(func.count())
                .select_from(Trial)
                .where(Trial.run_id == run_id, Trial.status.in_(_ACTIVE_TRIAL_STATUSES))
            )
            if active_trials:
                raise ConflictError(
                    f"Cannot delete run {run_id} while {active_trials} trial(s) are still active"
                )
            prefixes = list(
                await self._session.scalars(
                    select(Trial.artifact_prefix).where(Trial.run_id == run_id)
                )
            )
            record = DeletedRunRecord(
                run_id=run.id,
                run_name=run.name,
                status=run.status,
                deleted_trials=len(prefixes),
                artifact_prefixes=tuple(dict.fromkeys(prefix for prefix in prefixes if prefix)),
            )
            await self._session.delete(run)
        return record
