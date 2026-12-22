from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prismeval.config import Settings
from prismeval.db.enums import GradeDimension, TrialStatus
from prismeval.db.models import Case, EvalRun, Trial
from prismeval.db.types import db_clock_now
from prismeval.errors import ConflictError, LeaseLostError, NotFoundError, ValidationError
from prismeval.storage.base import ArtifactStore
from prismeval.tracer import TraceQueryService

from .attribution import AttributionEngine, summarize_grades
from .base import GradeItem, GradeSummary, TrialGradesResult
from .context import BaseGrader, GradeContext
from .efficiency import EfficiencyGrader
from .llm_judge import LLMJudgeGrader
from .outcome import OutcomeGrader
from .query import build_trial_grades
from .safety import SafetyGrader
from .trajectory import TrajectoryGrader
from .writer import GradeWriter


class DefaultGraderPipeline:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        artifact_store: ArtifactStore,
        settings: Settings,
        *,
        graders: Sequence[BaseGrader] | None = None,
        judge_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._artifact_store = artifact_store
        self._writer = GradeWriter(session_factory)
        self._attribution = AttributionEngine()
        self._graders = (
            tuple(graders)
            if graders is not None
            else (
                OutcomeGrader(),
                TrajectoryGrader(),
                EfficiencyGrader(),
                SafetyGrader(),
                LLMJudgeGrader(settings, transport=judge_transport),
            )
        )
        if len({(grader.name, grader.dimension) for grader in self._graders}) != len(self._graders):
            raise ValidationError("Duplicate grader name and dimension")

    async def grade(
        self,
        trial_id: UUID,
        artifact_prefix: str,
        grader_config: dict[str, Any],
        *,
        attempt: int | None = None,
        lease_owner: str | None = None,
        expected_status: TrialStatus | None = None,
    ) -> GradeSummary:
        context = await self.load_context(
            trial_id,
            artifact_prefix=artifact_prefix,
            grader_config=grader_config,
            attempt=attempt,
            lease_owner=lease_owner,
            expected_status=expected_status,
        )
        items = await self._grade_items(context)
        await self._writer.write_grades(
            trial_id=trial_id,
            items=items,
            attempt=context.attempt,
            lease_owner=lease_owner,
            expected_status=expected_status,
        )
        return summarize_grades(items)

    async def regrade_trial(
        self,
        trial_id: UUID,
        *,
        grader_config_override: dict[str, Any] | None = None,
    ) -> TrialGradesResult:
        context = await self.load_context(
            trial_id, grader_config=grader_config_override, regrade=True
        )
        items = await self._grade_items(context)
        records = await self._writer.write_grades(
            trial_id=trial_id, items=items, attempt=context.attempt
        )
        return build_trial_grades(trial_id, records)

    async def _grade_items(self, context: GradeContext) -> list[GradeItem]:
        items = []
        seen: set[tuple[str, GradeDimension]] = set()
        for grader in self._graders:
            item = await grader.evaluate(context)
            if item is not None:
                key = (item.grader_name, item.dimension)
                if key in seen:
                    raise ValidationError("Duplicate grader name and dimension")
                seen.add(key)
                items.append(item)
        self._attribution.apply(items)
        return items

    async def load_context(
        self,
        trial_id: UUID,
        *,
        artifact_prefix: str | None = None,
        grader_config: dict[str, Any] | None = None,
        attempt: int | None = None,
        lease_owner: str | None = None,
        expected_status: TrialStatus | None = None,
        regrade: bool = False,
    ) -> GradeContext:
        async with self._session_factory() as session:
            result = await session.execute(
                select(Trial, Case, EvalRun.runner_type, db_clock_now())
                .join(Case, Case.id == Trial.case_id)
                .join(EvalRun, EvalRun.id == Trial.run_id)
                .where(Trial.id == trial_id)
            )
            row = result.one_or_none()
            if lease_owner is not None or expected_status is not None:
                trial = row[0] if row is not None else None
                if (
                    trial is None
                    or attempt is None
                    or lease_owner is None
                    or expected_status != TrialStatus.GRADING
                    or trial.status != expected_status
                    or trial.attempt != attempt
                    or trial.lease_owner != lease_owner
                    or trial.lease_expires_at is None
                    or trial.lease_expires_at <= row[3]
                ):
                    raise LeaseLostError(f"Grade rejected by lease fencing for Trial {trial_id}")
            if row is None:
                raise NotFoundError(f"Trial {trial_id} not found")
            trial, case, runner_type, _ = row
            if regrade and trial.status != TrialStatus.SUCCEEDED:
                raise ConflictError(f"Trial {trial_id} must be succeeded before regrading")
            trace = await TraceQueryService(session, self._artifact_store).get_trial_trace(
                trial_id,
                view="flat",
            )
            return GradeContext(
                trial_id=trial_id,
                run_id=trial.run_id,
                case_id=trial.case_id,
                attempt=trial.attempt if attempt is None else attempt,
                artifact_prefix=trial.artifact_prefix
                if artifact_prefix is None
                else artifact_prefix,
                artifact_store=self._artifact_store,
                runner_type=runner_type,
                trial_status=trial.status,
                exit_code=trial.exit_code,
                duration_ms=trial.duration_ms,
                input_tokens=trial.input_tokens,
                output_tokens=trial.output_tokens,
                cache_read_tokens=trial.cache_read_tokens,
                cost_usd=trial.cost_usd,
                turn_count=trial.turn_count,
                error_type=trial.error_type,
                error_message=trial.error_message,
                case_title=case.title,
                case_prompt=case.prompt,
                case_input_payload=case.input_payload,
                case_tags=case.tags,
                case_grader_config=case.grader_config,
                grader_config=case.grader_config if grader_config is None else grader_config,
                trace=trace,
            )
