from __future__ import annotations

import random
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from math import ceil, comb, floor, isfinite
from statistics import fmean
from uuid import UUID

from prismeval.db.enums import EvalRunStatus, GradeDimension, TrialStatus
from prismeval.db.models import Case, Dataset, EvalRun, Trial
from prismeval.grader.base import GradeItem, GradeRecord
from prismeval.grader.query import build_trial_grades
from prismeval.tracer.schema import compute_cache_hit_rate

from .schemas import (
    CaseSummary,
    DimensionSummary,
    LatencyStats,
    MetricInterval,
    PassMode,
    RunSummary,
    TrialAnalyticsItem,
)

_TERMINAL_TRIALS = {
    TrialStatus.SUCCEEDED,
    TrialStatus.FAILED,
    TrialStatus.TIMEOUT,
    TrialStatus.CANCELLED,
}
_TERMINAL_RUNS = {EvalRunStatus.COMPLETED, EvalRunStatus.FAILED, EvalRunStatus.CANCELLED}
_COST_UNIT = Decimal("0.000001")


def _validate_pass_counts(n: int, c: int, k: int) -> None:
    if n < 1 or not 0 <= c <= n or not 1 <= k <= n:
        raise ValueError("Expected n >= 1, 0 <= c <= n, and 1 <= k <= n")


def pass_at_k(n: int, c: int, k: int) -> float:
    """Estimate the probability of at least one pass in k samples."""
    _validate_pass_counts(n, c, k)
    if n - c < k:
        return 1.0
    total = comb(n, k)
    return (total - comb(n - c, k)) / total


def pass_pow_k(n: int, c: int, k: int) -> float:
    """Estimate the probability of passing all k samples."""
    _validate_pass_counts(n, c, k)
    return comb(c, k) / comb(n, k) if c >= k else 0.0


def _interpolate(sorted_values: Sequence[int | float], percentile: float) -> float:
    position = (len(sorted_values) - 1) * (percentile / 100.0)
    lo, hi = floor(position), ceil(position)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (position - lo)


def compute_percentile(values: Sequence[int | float], percentile: float) -> float | None:
    if not 0 <= percentile <= 100:
        raise ValueError("Percentile must be between 0 and 100")
    if not all(map(isfinite, values)):
        raise ValueError("Percentile values must be finite")
    return round(_interpolate(sorted(values), percentile), 2) if values else None


def validate_bootstrap_options(n_resamples: int, confidence: float) -> None:
    if n_resamples < 100:
        raise ValueError("At least 100 bootstrap samples are required")
    if not 0.5 < confidence < 1.0:
        raise ValueError("Confidence must be greater than 0.5 and less than 1.0")


def paired_bootstrap_ci(
    deltas: Sequence[float], *, n_resamples: int = 2000, confidence: float = 0.95, seed: int = 42
) -> MetricInterval:
    validate_bootstrap_options(n_resamples, confidence)
    if not all(map(isfinite, deltas)):
        raise ValueError("Bootstrap deltas must be finite")
    size = len(deltas)
    point = fmean(deltas) if size else 0.0
    if size == 1:
        point = round(point, 6)
    low, high = point, point
    if size >= 2:
        rng = random.Random(seed)
        means = sorted(fmean(rng.choices(deltas, k=size)) for _ in range(n_resamples))
        tail = (1.0 - confidence) * 50
        low, high = _interpolate(means, tail), _interpolate(means, 100 - tail)
    return MetricInterval(
        point_estimate=point,
        ci_low=low,
        ci_high=high,
        confidence=confidence,
        sample_size=size,
        is_significant=size >= 2 and (low > 0 or high < 0),
    )


def evaluate_trial_pass(
    status: TrialStatus,
    grades: Sequence[GradeItem | GradeRecord],
    pass_mode: PassMode = PassMode.OVERALL,
) -> bool:
    if status != TrialStatus.SUCCEEDED:
        return False
    if pass_mode == PassMode.OUTCOME:
        grades = [grade for grade in grades if grade.dimension == GradeDimension.OUTCOME]
    return bool(grades) and all(grade.passed for grade in grades)


def count_failure_tags(trials: Iterable[TrialAnalyticsItem]) -> dict[str, int]:
    counts = Counter(
        trial.primary_failure_tag
        for trial in trials
        if not trial.passed and trial.primary_failure_tag
    )
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


def _trial_item(
    trial: Trial, grades: Sequence[GradeRecord], pass_mode: PassMode
) -> TrialAnalyticsItem:
    result = build_trial_grades(
        trial.id,
        grades,
        trial_status=trial.status,
        error_type=trial.error_type,
        error_message=trial.error_message,
    )
    overall = evaluate_trial_pass(trial.status, grades)
    outcome = evaluate_trial_pass(trial.status, grades, PassMode.OUTCOME)
    return TrialAnalyticsItem(
        trial_id=trial.id,
        sample_index=trial.sample_index,
        status=trial.status,
        attempt=trial.attempt,
        graded=result.graded,
        passed=overall if pass_mode == PassMode.OVERALL else outcome,
        overall_passed=overall if result.graded else None,
        outcome_passed=outcome if GradeDimension.OUTCOME in result.dimension_scores else None,
        has_safety_violation=any(
            grade.dimension == GradeDimension.SAFETY and not grade.passed for grade in grades
        ),
        primary_failure_tag=result.primary_failure_tag,
        failure_tags=result.failure_tags,
        dimension_scores=result.dimension_scores,
        duration_ms=trial.duration_ms,
        input_tokens=trial.input_tokens,
        output_tokens=trial.output_tokens,
        cache_read_tokens=trial.cache_read_tokens,
        cache_hit_rate=compute_cache_hit_rate(trial.input_tokens, trial.cache_read_tokens),
        cost_usd=trial.cost_usd,
        turn_count=trial.turn_count,
        error_type=trial.error_type,
    )


def _summarize_case(case: Case, trials: list[TrialAnalyticsItem]) -> CaseSummary:
    n = len(trials)
    passed = sum(trial.passed for trial in trials)
    durations = [trial.duration_ms for trial in trials if trial.duration_ms is not None]
    return CaseSummary(
        case_id=case.id,
        case_external_id=case.external_id,
        case_title=case.title,
        tags=case.tags,
        total_trials=n,
        completed_trials=sum(trial.status in _TERMINAL_TRIALS for trial in trials),
        passed_trials=passed,
        safety_violation_count=sum(trial.has_safety_violation for trial in trials),
        pass_at_1=pass_at_k(n, passed, 1),
        pass_at_k={str(k): pass_at_k(n, passed, k) for k in range(1, n + 1)},
        pass_pow_k={str(k): pass_pow_k(n, passed, k) for k in range(1, n + 1)},
        avg_cost_usd=sum(trial.cost_usd for trial in trials) / n,
        avg_duration_ms=round(fmean(durations), 2) if durations else None,
        avg_turns=round(fmean(trial.turn_count for trial in trials), 6),
        cache_hit_rate=compute_cache_hit_rate(
            sum(trial.input_tokens for trial in trials),
            sum(trial.cache_read_tokens for trial in trials),
        ),
        failure_tag_counts=count_failure_tags(trials),
        trials=trials,
    )


def _summarize_dimensions(
    trials: Sequence[TrialAnalyticsItem], grades_by_trial: Mapping[UUID, Sequence[GradeRecord]]
) -> dict[GradeDimension, DimensionSummary]:
    scores: dict[GradeDimension, list[float]] = defaultdict(list)
    passed: Counter[GradeDimension] = Counter()
    for trial in trials:
        grades = grades_by_trial.get(trial.trial_id, ())
        failed = {grade.dimension for grade in grades if not grade.passed}
        for dimension, score in trial.dimension_scores.items():
            scores[dimension].append(score)
            passed[dimension] += dimension not in failed
    return {
        dimension: DimensionSummary(
            dimension=dimension,
            graded_trials=len(scores[dimension]),
            passed_trials=passed[dimension],
            pass_rate=round(passed[dimension] / len(scores[dimension]), 6),
            avg_score=round(fmean(scores[dimension]), 6),
        )
        for dimension in GradeDimension
        if dimension in scores
    }


def summarize_run_data(
    run: EvalRun,
    dataset: Dataset,
    case_trials: Sequence[tuple[Case, Trial]],
    grades_by_trial: Mapping[UUID, Sequence[GradeRecord]],
    pass_mode: PassMode = PassMode.OVERALL,
) -> RunSummary:
    """Aggregate loaded hot data without issuing queries."""
    cases_by_id: dict[UUID, Case] = {}
    trials_by_case: dict[UUID, list[TrialAnalyticsItem]] = defaultdict(list)
    for case, trial in case_trials:
        cases_by_id[case.id] = case
        trials_by_case[case.id].append(
            _trial_item(trial, grades_by_trial.get(trial.id, ()), pass_mode)
        )

    cases = [
        _summarize_case(case, sorted(trials_by_case[case.id], key=lambda trial: trial.sample_index))
        for case in sorted(cases_by_id.values(), key=lambda case: case.external_id)
    ]
    trials = [trial for case in cases for trial in case.trials]
    completed = sum(case.completed_trials for case in cases)
    input_tokens = sum(trial.input_tokens for trial in trials)
    cache_tokens = sum(trial.cache_read_tokens for trial in trials)
    total_cost = sum((trial.cost_usd for trial in trials), Decimal("0.000000"))
    durations = [trial.duration_ms for trial in trials if trial.duration_ms is not None]
    counts = Counter(trial.status for trial in trials)
    ks = [str(k) for k in range(1, min((case.total_trials for case in cases), default=0) + 1)]
    pass_at = {k: round(fmean(case.pass_at_k[k] for case in cases), 6) for k in ks}

    return RunSummary(
        run_id=run.id,
        run_name=run.name,
        dataset_id=dataset.id,
        dataset_name=dataset.name,
        dataset_version=dataset.version,
        status=run.status,
        runner_type=run.runner_type,
        agent_name=run.agent_name,
        agent_version=run.agent_version,
        k=run.k,
        pass_mode=pass_mode,
        is_complete=run.status in _TERMINAL_RUNS and completed == len(trials),
        total_cases=len(cases),
        total_trials=len(trials),
        completed_trials=completed,
        graded_trials=sum(trial.graded for trial in trials),
        passed_trials=sum(case.passed_trials for case in cases),
        safety_violation_count=sum(case.safety_violation_count for case in cases),
        status_counts={status.value: counts[status] for status in TrialStatus},
        pass_at_1=pass_at.get("1", 0.0),
        pass_at_k=pass_at,
        pass_pow_k={k: round(fmean(case.pass_pow_k[k] for case in cases), 6) for k in ks},
        outcome_pass_rate=round(
            fmean(
                sum(trial.outcome_passed is True for trial in case.trials) / case.total_trials
                for case in cases
            ),
            6,
        )
        if cases
        else 0.0,
        dimensions=_summarize_dimensions(trials, grades_by_trial),
        failure_tag_counts=count_failure_tags(trials),
        total_input_tokens=input_tokens,
        total_output_tokens=sum(trial.output_tokens for trial in trials),
        total_cache_read_tokens=cache_tokens,
        cache_hit_rate=compute_cache_hit_rate(input_tokens, cache_tokens),
        total_cost_usd=total_cost,
        avg_cost_usd=(total_cost / len(trials)).quantize(_COST_UNIT) if trials else total_cost,
        avg_turns=round(fmean(trial.turn_count for trial in trials), 6) if trials else 0.0,
        latency=LatencyStats(
            count=len(durations),
            avg_ms=round(fmean(durations), 2) if durations else None,
            p50_ms=compute_percentile(durations, 50),
            p95_ms=compute_percentile(durations, 95),
            max_ms=max(durations, default=None),
        ),
        started_at=run.started_at,
        completed_at=run.completed_at,
        created_at=run.created_at,
        cases=cases,
    )
