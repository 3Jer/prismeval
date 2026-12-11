from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from prismeval.db.enums import EvalRunStatus, GradeDimension, RunnerType, TrialStatus


class PassMode(StrEnum):
    OVERALL = "overall"
    OUTCOME = "outcome"


class CaseDiffStatus(StrEnum):
    REGRESSION = "regression"
    IMPROVEMENT = "improvement"
    UNCHANGED_PASS = "unchanged_pass"
    UNCHANGED_FAIL = "unchanged_fail"


class MetricInterval(BaseModel):
    point_estimate: float
    ci_low: float
    ci_high: float
    confidence: float = 0.95
    sample_size: int
    is_significant: bool


class LatencyStats(BaseModel):
    count: int = 0
    avg_ms: float | None = None
    p50_ms: float | None = None
    p95_ms: float | None = None
    max_ms: int | None = None


class DimensionSummary(BaseModel):
    dimension: GradeDimension
    graded_trials: int
    passed_trials: int
    pass_rate: float
    avg_score: float


class TrialAnalyticsItem(BaseModel):
    trial_id: UUID
    sample_index: int
    status: TrialStatus
    attempt: int
    graded: bool
    passed: bool
    overall_passed: bool | None = None
    outcome_passed: bool | None = None
    has_safety_violation: bool = False
    primary_failure_tag: str | None = None
    failure_tags: list[str] = Field(default_factory=list)
    dimension_scores: dict[GradeDimension, float] = Field(default_factory=dict)
    duration_ms: int | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_hit_rate: float | None = None
    cost_usd: Decimal = Decimal("0.000000")
    turn_count: int = 0
    error_type: str | None = None


class CaseSummary(BaseModel):
    case_id: UUID
    case_external_id: str
    case_title: str
    tags: list[str] = Field(default_factory=list)
    total_trials: int
    completed_trials: int
    passed_trials: int
    safety_violation_count: int = 0
    pass_at_1: float
    pass_at_k: dict[str, float] = Field(default_factory=dict)
    pass_pow_k: dict[str, float] = Field(default_factory=dict)
    avg_cost_usd: Decimal = Decimal("0.000000")
    avg_duration_ms: float | None = None
    avg_turns: float = 0.0
    cache_hit_rate: float | None = None
    failure_tag_counts: dict[str, int] = Field(default_factory=dict)
    trials: list[TrialAnalyticsItem] = Field(default_factory=list)


class RunSummary(BaseModel):
    run_id: UUID
    run_name: str
    dataset_id: UUID
    dataset_name: str
    dataset_version: str
    status: EvalRunStatus
    runner_type: RunnerType
    agent_name: str
    agent_version: str
    k: int
    pass_mode: PassMode
    is_complete: bool
    total_cases: int
    total_trials: int
    completed_trials: int
    graded_trials: int
    passed_trials: int
    safety_violation_count: int
    status_counts: dict[str, int]
    pass_at_1: float
    pass_at_k: dict[str, float]
    pass_pow_k: dict[str, float]
    outcome_pass_rate: float
    dimensions: dict[GradeDimension, DimensionSummary] = Field(default_factory=dict)
    failure_tag_counts: dict[str, int] = Field(default_factory=dict)
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_cache_read_tokens: int = 0
    cache_hit_rate: float | None = None
    total_cost_usd: Decimal = Decimal("0.000000")
    avg_cost_usd: Decimal = Decimal("0.000000")
    avg_turns: float = 0.0
    latency: LatencyStats = Field(default_factory=LatencyStats)
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime
    cases: list[CaseSummary] = Field(default_factory=list)


class MetricDiff(BaseModel):
    baseline: float | None
    candidate: float | None
    delta: float | None
    relative_delta_pct: float | None = None
    ci: MetricInterval | None = None


class FailureTagDiffItem(BaseModel):
    tag: str
    baseline_count: int
    candidate_count: int
    delta: int


class CaseDiffItem(BaseModel):
    case_external_id: str
    case_title: str
    tags: list[str] = Field(default_factory=list)
    status: CaseDiffStatus
    baseline_case_id: UUID
    candidate_case_id: UUID
    baseline_pass_rate: float
    candidate_pass_rate: float
    delta_pass_rate: float
    baseline_passed_trials: int
    baseline_total_trials: int
    candidate_passed_trials: int
    candidate_total_trials: int
    baseline_safety_violations: int
    candidate_safety_violations: int
    new_safety_violation: bool
    baseline_avg_cost_usd: Decimal
    candidate_avg_cost_usd: Decimal
    delta_avg_cost_usd: Decimal
    baseline_avg_duration_ms: float | None = None
    candidate_avg_duration_ms: float | None = None
    delta_avg_duration_ms: float | None = None
    baseline_cache_hit_rate: float | None = None
    candidate_cache_hit_rate: float | None = None
    baseline_failure_tags: list[str] = Field(default_factory=list)
    candidate_failure_tags: list[str] = Field(default_factory=list)
    baseline_trial_id: UUID | None = None
    candidate_trial_id: UUID | None = None


class RunDiffReport(BaseModel):
    baseline_run_id: UUID
    candidate_run_id: UUID
    baseline_label: str  # f"{agent_name}@{agent_version} ({run_name})"
    candidate_label: str
    pass_mode: PassMode
    effective_k: int  # min(baseline_n, candidate_n) across matched cases
    matched_case_count: int
    baseline_only_cases: list[str] = Field(default_factory=list)
    candidate_only_cases: list[str] = Field(default_factory=list)
    baseline_is_complete: bool
    candidate_is_complete: bool
    low_sample_warning: bool  # matched_case_count < 5
    bootstrap_samples: int
    confidence: float
    seed: int
    regression_count: int
    improvement_count: int
    unchanged_pass_count: int
    unchanged_fail_count: int
    new_safety_violation_trials: int
    pass_at_1: MetricDiff
    pass_at_k: MetricDiff
    pass_pow_k: MetricDiff
    avg_cost_usd: MetricDiff
    avg_duration_ms: MetricDiff
    cache_hit_rate: MetricDiff
    failure_tag_diffs: list[FailureTagDiffItem] = Field(default_factory=list)
    cases: list[CaseDiffItem] = Field(default_factory=list)


class GateConfig(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    allow_incomplete: bool = False
    # 单 Run 绝对阈值
    min_pass_at_1: float | None = Field(default=None, ge=0.0, le=1.0)
    min_pass_pow_k: float | None = Field(default=None, ge=0.0, le=1.0)
    max_safety_violations: int | None = Field(default=None, ge=0)
    max_avg_cost_usd: float | None = Field(default=None, ge=0.0)
    max_p95_duration_ms: float | None = Field(default=None, ge=0.0)
    # A/B 回归阈值（需提供 baseline_run_id）
    max_pass_rate_drop: float | None = Field(default=None, ge=0.0, le=1.0)
    max_regressions: int | None = Field(default=None, ge=0)
    max_cost_increase_pct: float | None = Field(default=None, ge=0.0)
    max_new_safety_violations: int | None = Field(default=None, ge=0)
    require_significant_drop: bool = False


class GateCheckResult(BaseModel):
    rule: str
    passed: bool
    actual: float | int | None
    threshold: float | int
    message: str


class GateResult(BaseModel):
    passed: bool
    candidate_run_id: UUID
    baseline_run_id: UUID | None = None
    pass_mode: PassMode
    checks: list[GateCheckResult]
    summary: str
