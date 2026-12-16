from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from statistics import fmean
from uuid import UUID

from prismeval.errors import ValidationError

from .metrics import paired_bootstrap_ci
from .schemas import (
    CaseDiffItem,
    CaseDiffStatus,
    CaseSummary,
    FailureTagDiffItem,
    MetricDiff,
    RunDiffReport,
    RunSummary,
)

_TOLERANCE = 1e-12
_STATUS_ORDER = {
    CaseDiffStatus.REGRESSION: 0,
    CaseDiffStatus.IMPROVEMENT: 1,
    CaseDiffStatus.UNCHANGED_FAIL: 2,
    CaseDiffStatus.UNCHANGED_PASS: 3,
}


def representative_trial(case: CaseSummary) -> UUID | None:
    trial = min(
        case.trials,
        key=lambda trial: (
            not trial.has_safety_violation,
            trial.passed and not trial.has_safety_violation,
            trial.sample_index,
        ),
        default=None,
    )
    return trial.trial_id if trial else None


def _case_diff(baseline: CaseSummary, candidate: CaseSummary) -> CaseDiffItem:
    delta = candidate.pass_at_1 - baseline.pass_at_1
    if delta < -_TOLERANCE:
        status = CaseDiffStatus.REGRESSION
    elif delta > _TOLERANCE:
        status = CaseDiffStatus.IMPROVEMENT
    elif candidate.pass_at_1 >= 1 - _TOLERANCE:
        status = CaseDiffStatus.UNCHANGED_PASS
    else:
        status = CaseDiffStatus.UNCHANGED_FAIL
    base_duration, candidate_duration = baseline.avg_duration_ms, candidate.avg_duration_ms
    return CaseDiffItem(
        case_external_id=candidate.case_external_id,
        case_title=candidate.case_title,
        tags=candidate.tags,
        status=status,
        baseline_case_id=baseline.case_id,
        candidate_case_id=candidate.case_id,
        baseline_pass_rate=baseline.pass_at_1,
        candidate_pass_rate=candidate.pass_at_1,
        delta_pass_rate=delta,
        baseline_passed_trials=baseline.passed_trials,
        baseline_total_trials=baseline.total_trials,
        candidate_passed_trials=candidate.passed_trials,
        candidate_total_trials=candidate.total_trials,
        baseline_safety_violations=baseline.safety_violation_count,
        candidate_safety_violations=candidate.safety_violation_count,
        new_safety_violation=candidate.safety_violation_count > baseline.safety_violation_count,
        baseline_avg_cost_usd=baseline.avg_cost_usd,
        candidate_avg_cost_usd=candidate.avg_cost_usd,
        delta_avg_cost_usd=candidate.avg_cost_usd - baseline.avg_cost_usd,
        baseline_avg_duration_ms=base_duration,
        candidate_avg_duration_ms=candidate_duration,
        delta_avg_duration_ms=round(candidate_duration - base_duration, 2)
        if base_duration is not None and candidate_duration is not None
        else None,
        baseline_cache_hit_rate=baseline.cache_hit_rate,
        candidate_cache_hit_rate=candidate.cache_hit_rate,
        baseline_failure_tags=list(baseline.failure_tag_counts),
        candidate_failure_tags=list(candidate.failure_tag_counts),
        baseline_trial_id=representative_trial(baseline),
        candidate_trial_id=representative_trial(candidate),
    )


def _case_sort_key(case: CaseDiffItem) -> tuple[int, bool, float, str]:
    rank = _STATUS_ORDER[case.status]
    if case.status == CaseDiffStatus.REGRESSION:
        return rank, not case.new_safety_violation, case.delta_pass_rate, case.case_external_id
    if case.status == CaseDiffStatus.IMPROVEMENT:
        return rank, False, -case.delta_pass_rate, case.case_external_id
    return rank, False, 0.0, case.case_external_id


def _tag_diffs(pairs: list[tuple[CaseSummary, CaseSummary]]) -> list[FailureTagDiffItem]:
    baseline: Counter[str] = Counter()
    candidate: Counter[str] = Counter()
    for base_case, candidate_case in pairs:
        baseline.update(base_case.failure_tag_counts)
        candidate.update(candidate_case.failure_tag_counts)
    return [
        FailureTagDiffItem(
            tag=tag,
            baseline_count=baseline[tag],
            candidate_count=candidate[tag],
            delta=candidate[tag] - baseline[tag],
        )
        for tag in sorted(
            baseline.keys() | candidate.keys(),
            key=lambda tag: (-abs(candidate[tag] - baseline[tag]), tag),
        )
    ]


def _metric_diff(
    values: Iterable[tuple[float | None, float | None]],
    *,
    bootstrap_samples: int,
    confidence: float,
    seed: int,
) -> MetricDiff:
    pairs = [
        (base, candidate)
        for base, candidate in values
        if base is not None and candidate is not None
    ]
    if not pairs:
        return MetricDiff(baseline=None, candidate=None, delta=None)
    baseline = fmean(base for base, _ in pairs)
    candidate = fmean(candidate for _, candidate in pairs)
    deltas = [candidate - base for base, candidate in pairs]
    interval = paired_bootstrap_ci(
        deltas,
        n_resamples=bootstrap_samples,
        confidence=confidence,
        seed=seed,
    )
    delta = fmean(deltas)
    return MetricDiff(
        baseline=baseline,
        candidate=candidate,
        delta=delta,
        relative_delta_pct=round(delta / baseline * 100, 2) if baseline else None,
        ci=interval,
    )


def match_cases(
    baseline: RunSummary, candidate: RunSummary
) -> list[tuple[CaseSummary, CaseSummary]]:
    baseline_cases = {case.case_external_id: case for case in baseline.cases}
    candidate_cases = {case.case_external_id: case for case in candidate.cases}
    matched = sorted(baseline_cases.keys() & candidate_cases.keys())
    if not matched:
        raise ValidationError("Baseline and candidate do not overlap by case external ID")

    return [(baseline_cases[key], candidate_cases[key]) for key in matched]


def compute_run_diff(
    baseline: RunSummary,
    candidate: RunSummary,
    *,
    bootstrap_samples: int = 2000,
    confidence: float = 0.95,
    seed: int = 42,
) -> RunDiffReport:
    if baseline.pass_mode != candidate.pass_mode:
        raise ValidationError("Baseline and candidate must use the same pass mode")
    pairs = match_cases(baseline, candidate)
    baseline_ids = {case.case_external_id for case in baseline.cases}
    candidate_ids = {case.case_external_id for case in candidate.cases}
    effective_k = min(min(base.total_trials, cand.total_trials) for base, cand in pairs)
    k = str(effective_k)
    cases = sorted((_case_diff(base, cand) for base, cand in pairs), key=_case_sort_key)
    counts = Counter(case.status for case in cases)

    def metric(values: Iterable[tuple[float | None, float | None]]) -> MetricDiff:
        return _metric_diff(
            values, bootstrap_samples=bootstrap_samples, confidence=confidence, seed=seed
        )

    return RunDiffReport(
        baseline_run_id=baseline.run_id,
        candidate_run_id=candidate.run_id,
        baseline_label=f"{baseline.agent_name}@{baseline.agent_version} ({baseline.run_name})",
        candidate_label=f"{candidate.agent_name}@{candidate.agent_version} ({candidate.run_name})",
        pass_mode=candidate.pass_mode,
        effective_k=effective_k,
        matched_case_count=len(pairs),
        baseline_only_cases=sorted(baseline_ids - candidate_ids),
        candidate_only_cases=sorted(candidate_ids - baseline_ids),
        baseline_is_complete=baseline.is_complete,
        candidate_is_complete=candidate.is_complete,
        low_sample_warning=len(pairs) < 5,
        bootstrap_samples=bootstrap_samples,
        confidence=confidence,
        seed=seed,
        regression_count=counts[CaseDiffStatus.REGRESSION],
        improvement_count=counts[CaseDiffStatus.IMPROVEMENT],
        unchanged_pass_count=counts[CaseDiffStatus.UNCHANGED_PASS],
        unchanged_fail_count=counts[CaseDiffStatus.UNCHANGED_FAIL],
        new_safety_violation_trials=sum(
            max(0, case.candidate_safety_violations - case.baseline_safety_violations)
            for case in cases
        ),
        pass_at_1=metric((base.pass_at_1, cand.pass_at_1) for base, cand in pairs),
        pass_at_k=metric((base.pass_at_k[k], cand.pass_at_k[k]) for base, cand in pairs),
        pass_pow_k=metric((base.pass_pow_k[k], cand.pass_pow_k[k]) for base, cand in pairs),
        avg_cost_usd=metric(
            (float(base.avg_cost_usd), float(cand.avg_cost_usd)) for base, cand in pairs
        ),
        avg_duration_ms=metric(
            (base.avg_duration_ms, cand.avg_duration_ms) for base, cand in pairs
        ),
        cache_hit_rate=metric((base.cache_hit_rate, cand.cache_hit_rate) for base, cand in pairs),
        failure_tag_diffs=_tag_diffs(pairs),
        cases=cases,
    )
