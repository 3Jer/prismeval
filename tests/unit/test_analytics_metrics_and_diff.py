from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from math import comb
from uuid import uuid4

import pytest

from prismeval.analytics.diff import compute_run_diff
from prismeval.analytics.gate import evaluate_gate
from prismeval.analytics.metrics import (
    compute_percentile,
    evaluate_trial_pass,
    paired_bootstrap_ci,
    pass_at_k,
    pass_pow_k,
)
from prismeval.analytics.render import (
    OutputFormat,
    render_diff_report,
    render_gate_result,
    render_run_summary,
)
from prismeval.analytics.schemas import (
    CaseDiffStatus,
    CaseSummary,
    GateConfig,
    LatencyStats,
    PassMode,
    RunSummary,
    TrialAnalyticsItem,
)
from prismeval.db.enums import EvalRunStatus, GradeDimension, RunnerType, TrialStatus
from prismeval.errors import ValidationError
from prismeval.grader.base import GradeItem


@pytest.mark.parametrize("c", range(6))
@pytest.mark.parametrize("k", range(1, 6))
def test_pass_estimators(c: int, k: int) -> None:
    assert pass_at_k(5, c, k) == pytest.approx(1 - comb(5 - c, k) / comb(5, k))
    assert pass_pow_k(5, c, k) == pytest.approx(comb(c, k) / comb(5, k))


@pytest.mark.parametrize("args", [(0, 0, 1), (5, -1, 1), (5, 6, 1), (5, 0, 0), (5, 0, 6)])
def test_invalid_pass_estimator_inputs(args: tuple[int, int, int]) -> None:
    for estimate in (pass_at_k, pass_pow_k):
        with pytest.raises(ValueError):
            estimate(*args)


def test_compute_percentile() -> None:
    assert compute_percentile([], 95) is None
    assert compute_percentile([3], 95) == 3.0
    assert compute_percentile([50, 10, 30, 20], 50) == 25.0
    assert compute_percentile([50, 10, 30, 20], 95) == 47.0
    with pytest.raises(ValueError):
        compute_percentile([], 101)
    with pytest.raises(ValueError, match="finite"):
        compute_percentile([float("inf")], 50)


def test_bootstrap_interval() -> None:
    deltas = [0.2, 0.4, 0.1, 0.3, 0.6]
    interval = paired_bootstrap_ci(deltas, seed=11)
    assert interval == paired_bootstrap_ci(deltas, seed=11)
    assert interval.point_estimate == 0.32
    assert 0 < interval.ci_low < interval.point_estimate < interval.ci_high
    assert interval.is_significant
    assert not paired_bootstrap_ci([-0.1, 0, 0.1]).is_significant
    single = paired_bootstrap_ci([0.23456789])
    assert single.ci_low == single.ci_high == single.point_estimate == 0.234568
    assert not single.is_significant
    assert paired_bootstrap_ci([]).sample_size == 0
    with pytest.raises(ValueError):
        paired_bootstrap_ci([], n_resamples=99)


def test_trial_pass_requires_success_and_relevant_grades() -> None:
    outcome = GradeItem(
        grader_name="outcome", dimension=GradeDimension.OUTCOME, passed=True, score=1
    )
    safety = GradeItem(grader_name="safety", dimension=GradeDimension.SAFETY, passed=False, score=0)
    for status in (TrialStatus.FAILED, TrialStatus.TIMEOUT, TrialStatus.PENDING):
        assert not evaluate_trial_pass(status, [outcome], PassMode.OUTCOME)
    assert not evaluate_trial_pass(TrialStatus.SUCCEEDED, [])
    assert not evaluate_trial_pass(TrialStatus.SUCCEEDED, [safety], PassMode.OUTCOME)
    assert not evaluate_trial_pass(TrialStatus.SUCCEEDED, [outcome, safety])
    assert evaluate_trial_pass(TrialStatus.SUCCEEDED, [outcome, safety], PassMode.OUTCOME)


def _run(*cases: CaseSummary, complete: bool = True) -> RunSummary:
    return RunSummary(
        run_id=uuid4(),
        run_name="smoke",
        dataset_id=uuid4(),
        dataset_name="toy",
        dataset_version="v1",
        status=EvalRunStatus.COMPLETED if complete else EvalRunStatus.RUNNING,
        runner_type=RunnerType.MOCK,
        agent_name="agent",
        agent_version="v1",
        k=2,
        pass_mode=PassMode.OVERALL,
        is_complete=complete,
        total_cases=len(cases),
        total_trials=sum(c.total_trials for c in cases),
        completed_trials=sum(c.completed_trials for c in cases),
        graded_trials=sum(c.total_trials for c in cases),
        passed_trials=sum(c.passed_trials for c in cases),
        safety_violation_count=sum(c.safety_violation_count for c in cases),
        status_counts={},
        pass_at_1=sum(c.pass_at_1 for c in cases) / len(cases) if cases else 0,
        pass_at_k={},
        pass_pow_k={"1": 0.5, "2": 0.25},
        outcome_pass_rate=0,
        latency=LatencyStats(p95_ms=50),
        created_at=datetime.now(UTC),
        cases=list(cases),
    )


def _case(name: str, passed: int, *, safety: bool = False, cost: str = "0") -> CaseSummary:
    trials = [
        TrialAnalyticsItem(
            trial_id=uuid4(),
            sample_index=i,
            status=TrialStatus.SUCCEEDED,
            attempt=1,
            graded=True,
            passed=i < passed,
            has_safety_violation=safety and i == 1,
        )
        for i in range(2)
    ]
    return CaseSummary(
        case_id=uuid4(),
        case_external_id=name,
        case_title=name,
        total_trials=2,
        completed_trials=2,
        passed_trials=passed,
        safety_violation_count=int(safety),
        pass_at_1=passed / 2,
        pass_at_k={str(k): pass_at_k(2, passed, k) for k in (1, 2)},
        pass_pow_k={str(k): pass_pow_k(2, passed, k) for k in (1, 2)},
        avg_cost_usd=Decimal(cost),
        trials=trials,
        failure_tag_counts={"SafetyViolation": 1} if safety else {},
    )


def test_diff_aligns_external_ids_and_orders_cases() -> None:
    baseline = _run(_case("r", 2), _case("i", 0), _case("p", 2), _case("f", 1), _case("old", 2))
    regression = _case("r", 0, safety=True)
    improvement = _case("i", 2)
    candidate = _run(_case("new", 0), _case("f", 1), _case("p", 2), improvement, regression)
    report = compute_run_diff(baseline, candidate)
    assert report == compute_run_diff(baseline, candidate)
    assert [c.status for c in report.cases] == [
        CaseDiffStatus.REGRESSION,
        CaseDiffStatus.IMPROVEMENT,
        CaseDiffStatus.UNCHANGED_FAIL,
        CaseDiffStatus.UNCHANGED_PASS,
    ]
    assert report.cases[0].candidate_trial_id == regression.trials[1].trial_id
    assert report.cases[1].baseline_trial_id == baseline.cases[1].trials[0].trial_id
    assert report.cases[1].candidate_trial_id == improvement.trials[0].trial_id
    assert report.baseline_only_cases == ["old"]
    assert report.candidate_only_cases == ["new"]
    assert report.low_sample_warning and report.matched_case_count == 4
    assert report.effective_k == 2
    assert report.pass_at_1.baseline == report.pass_at_1.candidate == 0.625
    assert report.pass_at_1.ci.sample_size == 4
    assert report.new_safety_violation_trials == 1
    assert [(item.tag, item.delta) for item in report.failure_tag_diffs] == [("SafetyViolation", 1)]
    with pytest.raises(ValidationError, match="overlap"):
        compute_run_diff(baseline, _run(_case("elsewhere", 2)))


def test_gate_absolute_and_regression_thresholds() -> None:
    baseline, candidate = _run(_case("a", 2)), _run(_case("a", 0, safety=True, cost="1"))
    assert evaluate_gate(candidate, GateConfig(min_pass_pow_k=0.25)).passed
    assert not evaluate_gate(candidate, GateConfig(max_safety_violations=0)).passed
    config = GateConfig(max_pass_rate_drop=0, max_cost_increase_pct=1000)
    result = evaluate_gate(candidate, config, baseline=baseline)
    assert not result.passed and all(not check.passed for check in result.checks)
    assert next(c for c in result.checks if c.rule == "max_cost_increase_pct").actual is None
    assert evaluate_gate(baseline, GateConfig(max_cost_increase_pct=0), baseline=baseline).passed
    config = GateConfig(max_pass_rate_drop=0, require_significant_drop=True)
    assert evaluate_gate(candidate, config, baseline=baseline).passed
    baseline = _run(_case("a", 2), _case("b", 2))
    candidate = _run(_case("a", 0), _case("b", 0))
    assert not evaluate_gate(candidate, config, baseline=baseline).passed


def test_invalid_gate_configuration() -> None:
    with pytest.raises(ValidationError, match="At least one"):
        evaluate_gate(_run(), GateConfig())
    with pytest.raises(ValidationError, match="baseline"):
        evaluate_gate(_run(), GateConfig(max_regressions=0))
    with pytest.raises(ValidationError, match="incomplete"):
        evaluate_gate(_run(complete=False), GateConfig(min_pass_at_1=0))
    assert evaluate_gate(
        _run(complete=False), GateConfig(min_pass_at_1=0, allow_incomplete=True)
    ).passed


@pytest.mark.parametrize("format", ["table", "markdown", "json"])
def test_renderers(format: OutputFormat) -> None:
    baseline, candidate = _run(_case("toy | case", 2)), _run(_case("toy | case", 0))
    diff = compute_run_diff(baseline, candidate)
    result = evaluate_gate(candidate, GateConfig(max_regressions=0), baseline=baseline)
    outputs = [
        render_run_summary(candidate, format),
        render_diff_report(diff, format),
        render_gate_result(result, format),
    ]
    if format == "json":
        assert [json.loads(output) for output in outputs] == [
            item.model_dump(mode="json") for item in (candidate, diff, result)
        ]
    else:
        assert "Pass@1" in outputs[0]
        assert "regression" in outputs[1]
        assert "max_regressions" in outputs[2]
        if format == "markdown":
            assert r"toy \| case" in outputs[1]


def test_zero_baseline_cost_rejects_sub_microdollar_increase() -> None:
    baseline = _run(_case("a", 2), _case("b", 2), _case("c", 2))
    candidate = _run(_case("a", 2, cost="0.000001"), _case("b", 2), _case("c", 2))
    result = evaluate_gate(candidate, GateConfig(max_cost_increase_pct=100), baseline=baseline)
    assert not result.passed
    assert result.checks[0].actual is None


def test_diff_selects_first_safety_violation_even_when_outcome_passed() -> None:
    case = _case("a", 1, safety=True)
    case.trials[0].has_safety_violation = True
    case.safety_violation_count = 2
    report = compute_run_diff(_run(_case("a", 2)), _run(case))
    assert report.cases[0].candidate_trial_id == case.trials[0].trial_id
