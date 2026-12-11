from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence

from prismeval.db.enums import GradeDimension

from .base import AttributionResult, FailureTag, GradeItem, GradeRecord, GradeSummary

FAILURE_TAG_PRIORITY = {tag: index for index, tag in enumerate(FailureTag)}


class AttributionEngine:
    def analyze(self, items: Sequence[GradeItem | GradeRecord]) -> AttributionResult:
        failed = [item for item in items if not item.passed]
        tags = sorted(
            dict.fromkeys(item.failure_tag for item in failed if item.failure_tag),
            key=lambda tag: FAILURE_TAG_PRIORITY.get(tag, len(FAILURE_TAG_PRIORITY)),
        )
        evidence: dict[str, None] = {}
        for item in failed:
            span_ids = item.details.get("evidence_span_ids")
            if isinstance(span_ids, list):
                evidence.update(
                    dict.fromkeys(span_id for span_id in span_ids if isinstance(span_id, str))
                )
        primary = tags[0] if tags else None
        reason = None
        if failed:
            dimensions = ", ".join(dict.fromkeys(item.dimension.value for item in failed))
            reason = (
                f"Primary failure: {primary} (failed dimensions: {dimensions})"
                if primary
                else f"Failed dimensions: {dimensions}"
            )
        return AttributionResult(
            primary_failure_tag=primary,
            contributing_tags=tags,
            evidence_span_ids=list(evidence)[:20],
            reason=reason,
        )

    def apply(self, items: list[GradeItem]) -> AttributionResult:
        attribution = self.analyze(items)
        failed = next((item for item in items if not item.passed), None)
        if failed is not None:
            target = next(
                (item for item in items if item.dimension == GradeDimension.OUTCOME), failed
            )
            target.details["attribution"] = attribution.model_dump()
        return attribution


def summarize_grades(items: Sequence[GradeItem | GradeRecord]) -> GradeSummary:
    scores = defaultdict[GradeDimension, list[float]](list)
    for item in items:
        scores[item.dimension].append(item.score)
    attribution = AttributionEngine().analyze(items)
    return GradeSummary(
        passed=all(item.passed for item in items),
        dimension_scores={
            dimension: round(sum(values) / len(values), 4) for dimension, values in scores.items()
        },
        primary_failure_tag=attribution.primary_failure_tag,
        failure_tags=attribution.contributing_tags,
        evidence_span_ids=attribution.evidence_span_ids,
        attribution_reason=attribution.reason,
        items=[
            item
            if isinstance(item, GradeItem)
            else GradeItem.model_validate(item, from_attributes=True)
            for item in items
        ],
    )
