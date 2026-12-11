from __future__ import annotations

from math import isfinite
from re import Pattern
from typing import Any

from pydantic import BaseModel, Field

from prismeval.db.enums import GradeDimension

from .base import FailureTag, GradeItem
from .context import GradeContext


class _OutcomeConfig(BaseModel):
    pass_threshold: float = Field(default=1.0, ge=0, le=1)
    ignore_verifier: bool = False
    expected_exit_code: int | None = None
    output_exact: str | None = None
    output_contains: list[str] = Field(default_factory=list)
    output_not_contains: list[str] = Field(default_factory=list)
    output_regex: Pattern[str] | None = None
    require_patch: bool = False
    patch_contains: list[str] = Field(default_factory=list)


async def _assertions(context: GradeContext, config: _OutcomeConfig) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []

    def check(name: str, passed: bool) -> None:
        results.append({"check": name, "passed": passed})

    if config.expected_exit_code is not None:
        check("expected_exit_code", context.exit_code == config.expected_exit_code)
    if (
        config.output_exact is not None
        or config.output_contains
        or config.output_not_contains
        or config.output_regex is not None
    ):
        output = await context.get_output_summary()
        if config.output_exact is not None:
            check("output_exact", output == config.output_exact)
        for value in config.output_contains:
            check("output_contains", output is not None and value in output)
        for value in config.output_not_contains:
            check("output_not_contains", output is not None and value not in output)
        if config.output_regex is not None:
            check(
                "output_regex",
                output is not None and config.output_regex.search(output) is not None,
            )
    if config.require_patch or config.patch_contains:
        patch = await context.get_patch_diff()
        if config.require_patch:
            check("require_patch", bool(patch and patch.strip()))
        for value in config.patch_contains:
            check("patch_contains", patch is not None and value in patch)
    return results


def _finite_reward(value: Any) -> float | None:
    if type(value) not in (float, int):
        return None
    try:
        reward = float(value)
    except OverflowError:
        return None
    return reward if isfinite(reward) else None


class OutcomeGrader:
    name = "outcome"
    dimension = GradeDimension.OUTCOME

    async def evaluate(self, context: GradeContext) -> GradeItem:
        config = context.config(self.name, _OutcomeConfig)
        verifier = None if config.ignore_verifier else await context.get_verifier()
        evidence = (context.verifier_span() if verifier else None) or context.root_span()
        details = {
            "source": "verifier" if verifier else "execution_fallback",
            "primary_reward": _finite_reward(verifier.get("primary_reward")) if verifier else None,
            "reward_valid": verifier.get("reward_valid") is True if verifier else None,
            "pass_threshold": config.pass_threshold,
            "checks": [],
            "evidence_span_ids": [evidence.span_id] if evidence is not None else [],
        }
        tag = None
        reason = None
        if verifier and (not details["reward_valid"] or details["primary_reward"] is None):
            score, tag = 0.0, FailureTag.VERIFIER_INVALID
            reason = "Verifier did not report a valid reward"
        else:
            checks = await _assertions(context, config)
            details["checks"] = checks
            assertion_score = (
                sum(check["passed"] for check in checks) / len(checks) if checks else 1.0
            )
            if checks and not all(check["passed"] for check in checks):
                tag, reason = FailureTag.ASSERTION_FAILED, "Outcome assertions failed"
            if verifier:
                verifier_score = min(1.0, max(0.0, details["primary_reward"]))
                score = (
                    round((verifier_score + round(assertion_score, 4)) / 2, 4)
                    if checks
                    else verifier_score
                )
                if verifier_score < config.pass_threshold:
                    tag = FailureTag.VERIFIER_FAILED
                    reason = f"Verifier reward {verifier_score} < threshold {config.pass_threshold}"
            elif checks:
                details["source"] = "assertions"
                score = round(assertion_score, 4)
            else:
                ok = context.error_type is None and context.exit_code in (None, 0)
                score = float(ok)
                if not ok:
                    tag, reason = (
                        FailureTag.EXECUTION_ERROR,
                        "Execution did not complete successfully",
                    )
        return GradeItem(
            grader_name=self.name,
            dimension=self.dimension,
            passed=tag is None,
            score=score,
            failure_tag=tag,
            reason=reason,
            details=details,
        )
