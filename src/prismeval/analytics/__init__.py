from __future__ import annotations

from .diff import compute_run_diff
from .gate import evaluate_gate
from .metrics import (
    compute_percentile,
    evaluate_trial_pass,
    paired_bootstrap_ci,
    pass_at_k,
    pass_pow_k,
    summarize_run_data,
)
from .render import render_diff_report, render_gate_result, render_run_summary
from .schemas import (
    CaseDiffItem,
    CaseDiffStatus,
    CaseSummary,
    DimensionSummary,
    FailureTagDiffItem,
    GateCheckResult,
    GateConfig,
    GateResult,
    LatencyStats,
    MetricDiff,
    MetricInterval,
    PassMode,
    RunDiffReport,
    RunSummary,
    TrialAnalyticsItem,
)
from .service import AnalyticsService

__all__ = [
    "AnalyticsService",
    "CaseDiffItem",
    "CaseDiffStatus",
    "CaseSummary",
    "DimensionSummary",
    "FailureTagDiffItem",
    "GateCheckResult",
    "GateConfig",
    "GateResult",
    "LatencyStats",
    "MetricDiff",
    "MetricInterval",
    "PassMode",
    "RunDiffReport",
    "RunSummary",
    "TrialAnalyticsItem",
    "compute_percentile",
    "compute_run_diff",
    "evaluate_gate",
    "evaluate_trial_pass",
    "paired_bootstrap_ci",
    "pass_at_k",
    "pass_pow_k",
    "render_diff_report",
    "render_gate_result",
    "render_run_summary",
    "summarize_run_data",
]
