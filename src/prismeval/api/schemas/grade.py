from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from prismeval.grader.base import GradeRecord, GradeSummary, TrialGradesResult


class GradeResultResponse(GradeRecord):
    pass


class GradeSummaryResponse(GradeSummary):
    pass


class TrialGradesResponse(TrialGradesResult):
    grades: list[GradeResultResponse]


class TrialRegradeRequest(BaseModel):
    grader_config: dict[str, Any] | None = None
