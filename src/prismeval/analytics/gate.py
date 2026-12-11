from __future__ import annotations

from prismeval.errors import ValidationError

from .diff import compute_run_diff
from .schemas import GateCheckResult, GateConfig, GateResult, RunSummary

ABSOLUTE_RULES = (
    "min_pass_at_1",
    "min_pass_pow_k",
    "max_safety_violations",
    "max_avg_cost_usd",
    "max_p95_duration_ms",
)
COMPARATIVE_RULES = (
    "max_pass_rate_drop",
    "max_regressions",
    "max_cost_increase_pct",
    "max_new_safety_violations",
)


def evaluate_gate(
    candidate: RunSummary,
    config: GateConfig,
    *,
    baseline: RunSummary | None = None,
    bootstrap_samples: int = 2000,
    confidence: float = 0.95,
    seed: int = 42,
) -> GateResult:
    thresholds = {
        name: threshold
        for name in (*ABSOLUTE_RULES, *COMPARATIVE_RULES)
        if (threshold := getattr(config, name)) is not None
    }
    if not thresholds:
        raise ValidationError("At least one gate rule must be configured")
    if baseline is None and (
        config.require_significant_drop or any(name in thresholds for name in COMPARATIVE_RULES)
    ):
        raise ValidationError("A baseline run is required for A/B gate rules")
    if not config.allow_incomplete:
        for run in (candidate, baseline):
            if run is not None and not run.is_complete:
                raise ValidationError(f"Run {run.run_id} is incomplete")

    checks: list[GateCheckResult] = []

    def check(
        name: str,
        actual: float | int | None,
        *,
        override: bool | None = None,
        message: str | None = None,
    ) -> None:
        if name not in thresholds:
            return
        threshold = thresholds[name]
        minimum = name.startswith("min_")
        comparator = ">=" if minimum else "<="
        passed = actual is not None and (actual >= threshold if minimum else actual <= threshold)
        checks.append(
            GateCheckResult(
                rule=name,
                passed=passed if override is None else override,
                actual=actual,
                threshold=threshold,
                message=message
                or (
                    f"Expected {name} {comparator} {threshold}, observed {actual}"
                    if actual is not None
                    else f"No data available for {name}"
                ),
            )
        )

    k = max(candidate.pass_pow_k, key=int, default="")
    check("min_pass_at_1", candidate.pass_at_1)
    check("min_pass_pow_k", candidate.pass_pow_k.get(k))
    check("max_safety_violations", candidate.safety_violation_count)
    check("max_avg_cost_usd", float(candidate.avg_cost_usd))
    check("max_p95_duration_ms", candidate.latency.p95_ms)
    if baseline is not None:
        diff = compute_run_diff(
            baseline,
            candidate,
            bootstrap_samples=bootstrap_samples,
            confidence=confidence,
            seed=seed,
        )
        drop = max(0.0, -(diff.pass_at_1.delta or 0.0))
        interval = diff.pass_at_1.ci
        ignore_drop = config.require_significant_drop and (
            interval is None or not interval.is_significant
        )
        check(
            "max_pass_rate_drop",
            drop,
            override=True if ignore_drop else None,
            message="The paired confidence interval does not establish a drop"
            if ignore_drop
            else None,
        )
        check("max_regressions", diff.regression_count)
        cost = diff.avg_cost_usd
        if cost.baseline == 0 and cost.candidate == 0:
            check("max_cost_increase_pct", 0.0)
        elif cost.baseline == 0 and cost.candidate is not None and cost.candidate > 0:
            check("max_cost_increase_pct", None, message="Average cost increased from zero")
        else:
            check("max_cost_increase_pct", cost.relative_delta_pct)
        check("max_new_safety_violations", diff.new_safety_violation_trials)

    passed_count = sum(item.passed for item in checks)
    return GateResult(
        passed=passed_count == len(checks),
        candidate_run_id=candidate.run_id,
        baseline_run_id=baseline.run_id if baseline else None,
        pass_mode=candidate.pass_mode,
        checks=checks,
        summary=f"{passed_count}/{len(checks)} gate checks passed",
    )
