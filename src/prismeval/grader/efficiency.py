from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, Field

from prismeval.db.enums import GradeDimension
from prismeval.tracer.schema import compute_cache_hit_rate

from .base import FailureTag, GradeItem
from .context import GradeContext


class _EfficiencyConfig(BaseModel):
    max_cost_usd: Decimal | None = Field(default=None, ge=0)
    max_tokens: int | None = Field(default=None, ge=1)
    max_duration_ms: int | None = Field(default=None, ge=1)
    max_turns: int | None = Field(default=None, ge=1)
    min_cache_hit_rate: float | None = Field(default=None, ge=0, le=1)


class EfficiencyGrader:
    name = "efficiency"
    dimension = GradeDimension.EFFICIENCY

    async def evaluate(self, context: GradeContext) -> GradeItem:
        config = context.config(self.name, _EfficiencyConfig)
        root = context.root_span()
        summary = context.trace.summary
        metrics = summary if summary.total_spans else context
        total_tokens = metrics.input_tokens + metrics.output_tokens
        hit_rate = (
            summary.cache_hit_rate
            if summary.total_spans
            else compute_cache_hit_rate(metrics.input_tokens, metrics.cache_read_tokens)
        )
        checks = [
            {"check": name, "passed": actual <= maximum}
            for name, actual, maximum in (
                ("max_cost_usd", metrics.cost_usd, config.max_cost_usd),
                ("max_tokens", total_tokens, config.max_tokens),
                ("max_duration_ms", metrics.duration_ms or 0, config.max_duration_ms),
                ("max_turns", metrics.turn_count, config.max_turns),
            )
            if maximum is not None
        ]
        if config.min_cache_hit_rate is not None and metrics.input_tokens > 0:
            checks.append(
                {
                    "check": "min_cache_hit_rate",
                    "passed": (hit_rate or 0.0) >= config.min_cache_hit_rate,
                }
            )
        failed = [check["check"] for check in checks if not check["passed"]]
        tag = None
        if failed:
            tag = (
                FailureTag.LOW_CACHE_HIT_RATE
                if failed == ["min_cache_hit_rate"]
                else FailureTag.BUDGET_EXCEEDED
            )
        return GradeItem(
            grader_name=self.name,
            dimension=self.dimension,
            passed=not failed,
            score=round(1 - len(failed) / len(checks), 4) if checks else 1.0,
            failure_tag=tag,
            reason=f"Efficiency checks failed: {', '.join(failed)}" if failed else None,
            details={
                "cost_usd": str(metrics.cost_usd),
                "input_tokens": metrics.input_tokens,
                "output_tokens": metrics.output_tokens,
                "total_tokens": total_tokens,
                "cache_read_tokens": metrics.cache_read_tokens,
                "cache_write_tokens": getattr(metrics, "cache_write_tokens", 0),
                "cost_source": root.attributes.get("prismeval.cost_source", "unknown")
                if root
                else "unknown",
                "cache_hit_rate": hit_rate,
                "duration_ms": metrics.duration_ms or 0,
                "turn_count": metrics.turn_count,
                "compact_event_count": summary.compact_event_count,
                "checks": checks,
            },
        )
