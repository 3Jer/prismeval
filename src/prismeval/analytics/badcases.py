from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import Select, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from prismeval.db.engine import commit_on_success, mysql_error_code
from prismeval.db.enums import TrialStatus
from prismeval.db.models import Case, Dataset, EvalRun, Trial
from prismeval.errors import ConflictError, NotFoundError
from prismeval.grader.base import GradeRecord, TrialGradesResult
from prismeval.grader.query import GradeQueryService, build_trial_grades, current_grades


class BadcaseTrialItem(BaseModel):
    trial_id: UUID
    case_id: UUID
    case_external_id: str
    case_title: str
    sample_index: int
    primary_failure_tag: str | None
    failure_tags: list[str]
    evidence_span_ids: list[str]
    attribution_reason: str | None
    duration_ms: int | None
    cost_usd: Decimal


class BadcaseGroup(BaseModel):
    failure_tag: str
    count: int
    case_count: int
    trials: list[BadcaseTrialItem]


class RunBadcasesResponse(BaseModel):
    run_id: UUID
    total_failed_trials: int
    groups: list[BadcaseGroup]


class PromoteBadcaseRequest(BaseModel):
    target_dataset_name: str = Field(min_length=1, max_length=128)
    target_dataset_version: str = Field(min_length=1, max_length=64)
    external_id: str | None = Field(default=None, min_length=1, max_length=128)
    extra_tags: list[str] = Field(default_factory=list)


class PromoteBadcaseResponse(BaseModel):
    created: bool
    dataset_id: UUID
    dataset_name: str
    dataset_version: str
    case_id: UUID
    external_id: str
    tags: list[str]


def is_badcase(trial: Trial, grades: TrialGradesResult) -> bool:
    return grades.overall_passed is False or trial.status in {
        TrialStatus.FAILED,
        TrialStatus.TIMEOUT,
    }


def group_badcases(
    run_id: UUID, items: list[BadcaseTrialItem], failure_tag: str | None = None
) -> RunBadcasesResponse:
    grouped = defaultdict(list)
    for item in items:
        tag = item.primary_failure_tag or "Uncategorized"
        if failure_tag is None or tag == failure_tag:
            grouped[tag].append(item)
    groups = [
        BadcaseGroup(
            failure_tag=tag,
            count=len(trials),
            case_count=len({t.case_id for t in trials}),
            trials=trials,
        )
        for tag, trials in grouped.items()
    ]
    groups.sort(key=lambda group: (-group.count, group.failure_tag))
    return RunBadcasesResponse(
        run_id=run_id, total_failed_trials=sum(g.count for g in groups), groups=groups
    )


def regression_case(
    source: Case,
    trial: Trial,
    grades: TrialGradesResult,
    dataset_id: UUID,
    external_id: str,
    extra_tags: list[str],
) -> Case:
    tag = grades.primary_failure_tag or "Uncategorized"
    tags = dict.fromkeys([*source.tags, "badcase", f"failure:{tag}", *extra_tags])
    return Case(
        dataset_id=dataset_id,
        external_id=external_id,
        title=source.title,
        prompt=source.prompt,
        grader_config=source.grader_config,
        tags=list(tags),
        input_payload={
            **source.input_payload,
            "_badcase_source": {
                "source_run_id": str(trial.run_id),
                "source_trial_id": str(trial.id),
                "primary_failure_tag": grades.primary_failure_tag,
                "evidence_span_ids": grades.evidence_span_ids,
            },
        },
    )


class BadcaseService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_badcases(
        self, run_id: UUID, failure_tag: str | None = None
    ) -> RunBadcasesResponse:
        if await self.session.scalar(select(EvalRun.id).where(EvalRun.id == run_id)) is None:
            raise NotFoundError(f"Run {run_id} not found")
        records: dict[tuple[UUID, int], list[GradeRecord]] = defaultdict(list)
        rows = await self.session.scalars(current_grades().where(Trial.run_id == run_id))
        for row in rows:
            records[row.trial_id, row.attempt].append(GradeRecord.model_validate(row))
        trials = await self.session.execute(
            select(Trial, Case.external_id, Case.title)
            .join(Case)
            .options(
                load_only(
                    Trial.id,
                    Trial.attempt,
                    Trial.case_id,
                    Trial.sample_index,
                    Trial.status,
                    Trial.error_type,
                    Trial.error_message,
                    Trial.duration_ms,
                    Trial.cost_usd,
                )
            )
            .where(Trial.run_id == run_id)
            .order_by(Case.external_id, Trial.sample_index)
        )
        items = []
        for trial, external_id, title in trials:
            grades = build_trial_grades(
                trial.id,
                records[trial.id, trial.attempt],
                trial_status=trial.status,
                error_type=trial.error_type,
                error_message=trial.error_message,
            )
            if is_badcase(trial, grades):
                items.append(
                    BadcaseTrialItem(
                        trial_id=trial.id,
                        case_id=trial.case_id,
                        case_external_id=external_id,
                        case_title=title,
                        sample_index=trial.sample_index,
                        duration_ms=trial.duration_ms,
                        cost_usd=trial.cost_usd,
                        primary_failure_tag=grades.primary_failure_tag,
                        failure_tags=grades.failure_tags,
                        evidence_span_ids=grades.evidence_span_ids,
                        attribution_reason=grades.attribution_reason,
                    )
                )
        return group_badcases(run_id, items, failure_tag)

    async def _get_or_create[T: (Dataset, Case)](
        self, statement: Select[tuple[T]], new: T
    ) -> tuple[T, bool]:
        existing = await self.session.scalar(statement)
        if existing is not None:
            return existing, False
        try:
            async with self.session.begin_nested():
                self.session.add(new)
                await self.session.flush()
        except IntegrityError as exc:
            # A concurrent insert won. READ COMMITTED sees it after savepoint rollback.
            if mysql_error_code(exc) != 1062:
                raise
            existing = await self.session.scalar(statement)
            if existing is None:
                raise
            return existing, False
        return new, True

    async def promote(self, trial_id: UUID, body: PromoteBadcaseRequest) -> PromoteBadcaseResponse:
        async with commit_on_success(self.session):
            row = (
                await self.session.execute(
                    select(Trial, Case).join(Case).where(Trial.id == trial_id)
                )
            ).one_or_none()
            if row is None:
                raise ConflictError(f"Trial {trial_id} does not exist")
            trial, source = row
            grades = await GradeQueryService(self.session).get_trial_grades(trial_id)
            if not is_badcase(trial, grades):
                raise ConflictError(f"Trial {trial_id} has no failed result")
            name, version = body.target_dataset_name, body.target_dataset_version
            dataset, _ = await self._get_or_create(
                select(Dataset).where(Dataset.name == name, Dataset.version == version),
                Dataset(name=name, version=version, metadata_={"kind": "regression"}),
            )
            external_id = body.external_id or source.external_id
            case, created = await self._get_or_create(
                select(Case).where(Case.dataset_id == dataset.id, Case.external_id == external_id),
                regression_case(source, trial, grades, dataset.id, external_id, body.extra_tags),
            )
            return PromoteBadcaseResponse(
                created=created,
                dataset_id=dataset.id,
                dataset_name=name,
                dataset_version=version,
                case_id=case.id,
                external_id=case.external_id,
                tags=case.tags,
            )


def render_badcases(report: RunBadcasesResponse, fmt: str) -> str:
    if fmt == "json":
        return report.model_dump_json(indent=2)
    lines = [f"Run {report.run_id} · {report.total_failed_trials} failed trials"]
    for group in report.groups:
        heading = f"{group.failure_tag} · {group.count} trials · {group.case_count} cases"
        lines.extend(
            ["", ("## " if fmt == "markdown" else "") + heading, "Case | Sample | Trial | Evidence"]
        )
        if fmt == "markdown":
            lines.append("--- | --- | --- | ---")
        for trial in group.trials:
            lines.append(
                f"{trial.case_external_id} | {trial.sample_index} | {trial.trial_id} | "
                + ", ".join(trial.evidence_span_ids)
            )
    return "\n".join(lines)
