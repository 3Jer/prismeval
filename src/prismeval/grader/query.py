from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from prismeval.db.enums import TrialStatus
from prismeval.db.models import GradeResult, Trial
from prismeval.errors import NotFoundError

from .attribution import summarize_grades
from .base import AttributionResult, FailureTag, GradeRecord, TrialGradesResult


def _stored_attribution(records: Sequence[GradeRecord]) -> AttributionResult | None:
    for record in records:
        if payload := record.details.get("attribution"):
            try:
                return AttributionResult.model_validate(payload)
            except PydanticValidationError:
                continue
    return None


def _ungraded_trial_failure(
    trial_status: TrialStatus | None,
    error_type: str | None,
    error_message: str | None,
) -> tuple[str | None, list[str], str | None]:
    if trial_status == TrialStatus.TIMEOUT:
        tag = FailureTag.EXECUTION_TIMEOUT.value
        reason = f"Trial timed out ({error_type or tag})"
    elif trial_status == TrialStatus.FAILED:
        tag = FailureTag.EXECUTION_ERROR.value
        reason = f"Trial failed ({error_type or tag})"
    else:
        return None, [], None
    if error_message:
        reason = f"{reason}: {error_message}"
    return tag, [tag], reason


def build_trial_grades(
    trial_id: UUID,
    records: Sequence[GradeRecord],
    *,
    trial_status: TrialStatus | None = None,
    error_type: str | None = None,
    error_message: str | None = None,
) -> TrialGradesResult:
    grades = sorted(records, key=lambda row: (row.dimension, row.grader_name))
    if not grades:
        primary, tags, reason = _ungraded_trial_failure(trial_status, error_type, error_message)
        return TrialGradesResult(
            trial_id=trial_id,
            graded=False,
            overall_passed=None,
            primary_failure_tag=primary,
            failure_tags=tags,
            attribution_reason=reason,
        )
    summary = summarize_grades(grades)
    # Preserve the original order of evidence and tied tags after rows are sorted for display.
    attribution = _stored_attribution(grades) if not summary.passed else None
    return TrialGradesResult(
        trial_id=trial_id,
        graded=True,
        overall_passed=summary.passed,
        dimension_scores=summary.dimension_scores,
        primary_failure_tag=attribution.primary_failure_tag
        if attribution
        else summary.primary_failure_tag,
        failure_tags=attribution.contributing_tags if attribution else summary.failure_tags,
        evidence_span_ids=attribution.evidence_span_ids
        if attribution
        else summary.evidence_span_ids,
        attribution_reason=attribution.reason if attribution else summary.attribution_reason,
        grades=grades,
    )


def current_grades() -> Select[tuple[GradeResult]]:
    return select(GradeResult).join(Trial).where(GradeResult.attempt == Trial.attempt)


class GradeQueryService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_trial_grades(self, trial_id: UUID) -> TrialGradesResult:
        row = (
            await self._session.execute(
                select(Trial.status, Trial.error_type, Trial.error_message).where(
                    Trial.id == trial_id
                )
            )
        ).one_or_none()
        if row is None:
            raise NotFoundError(f"Trial {trial_id} not found")
        status, error_type, error_message = row
        rows = await self._session.scalars(current_grades().where(Trial.id == trial_id))
        return build_trial_grades(
            trial_id,
            [GradeRecord.model_validate(item) for item in rows],
            trial_status=status,
            error_type=error_type,
            error_message=error_message,
        )
