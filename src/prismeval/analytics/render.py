from __future__ import annotations

from decimal import Decimal
from typing import Literal

from .schemas import GateResult, RunDiffReport, RunSummary

type OutputFormat = Literal["table", "markdown", "json"]
type Cell = str | int | float | Decimal | None


def _table(headers: tuple[str, ...], rows: list[tuple[Cell, ...]], format: OutputFormat) -> str:
    def cell(value: Cell) -> str:
        return "—" if value is None else str(value).replace("\r", " ").replace("\n", " ")

    data = [headers, *(tuple(cell(value) for value in row) for row in rows)]
    if format == "markdown":

        def line(row: tuple[str, ...]) -> str:
            return "| " + " | ".join(value.replace("|", r"\|") for value in row) + " |"

        return "\n".join([line(headers), line(tuple("---" for _ in headers)), *map(line, data[1:])])
    widths = [max(map(len, column)) for column in zip(*data, strict=True)]
    return "\n".join(
        "  ".join(value.ljust(width) for value, width in zip(row, widths, strict=True)).rstrip()
        for row in data
    )


def render_run_summary(summary: RunSummary, format: OutputFormat = "table") -> str:
    if format == "json":
        return summary.model_dump_json(indent=2)
    rows: list[tuple[Cell, ...]] = [
        ("Run ID", str(summary.run_id)),
        ("Status", summary.status),
        ("Completed trials", f"{summary.completed_trials}/{summary.total_trials}"),
        ("Pass mode", summary.pass_mode),
        ("Pass@1", summary.pass_at_1),
        ("Outcome pass rate", summary.outcome_pass_rate),
        ("Safety violations", summary.safety_violation_count),
        ("Average cost (USD)", summary.avg_cost_usd),
        ("P95 duration (ms)", summary.latency.p95_ms),
        ("Cache hit rate", summary.cache_hit_rate),
    ]
    rows.extend((f"Pass@{k}", value) for k, value in summary.pass_at_k.items() if k != "1")
    rows.extend((f"Pass^{k}", value) for k, value in summary.pass_pow_k.items())
    return _table(("Metric", "Value"), rows, format)


def render_diff_report(report: RunDiffReport, format: OutputFormat = "table") -> str:
    if format == "json":
        return report.model_dump_json(indent=2)
    metrics = [
        ("Pass@1", report.pass_at_1),
        (f"Pass@{report.effective_k}", report.pass_at_k),
        (f"Pass^{report.effective_k}", report.pass_pow_k),
        ("Average cost (USD)", report.avg_cost_usd),
        ("Average duration (ms)", report.avg_duration_ms),
        ("Cache hit rate", report.cache_hit_rate),
    ]
    rows = [
        (
            name,
            metric.baseline,
            metric.candidate,
            metric.delta,
            f"[{metric.ci.ci_low:.6g}, {metric.ci.ci_high:.6g}]" if metric.ci else None,
        )
        for name, metric in metrics
    ]
    cases = [
        (
            case.case_external_id,
            case.status,
            case.baseline_pass_rate,
            case.candidate_pass_rate,
            "yes" if case.new_safety_violation else "no",
        )
        for case in report.cases
    ]
    heading = (
        f"{report.baseline_label} → {report.candidate_label}\n\n"
        f"{report.matched_case_count} matched cases, {report.regression_count} regressions, "
        f"{report.improvement_count} improvements, "
        f"{report.new_safety_violation_trials} new safety violations"
    )
    if report.low_sample_warning:
        heading += "\nFewer than five matched cases"
    sections = [
        heading,
        _table(
            ("Metric", "Baseline", "Candidate", "Delta", f"{report.confidence:.0%} CI"),
            rows,
            format,
        ),
        _table(
            ("Case", "Status", "Baseline pass rate", "Candidate pass rate", "New safety violation"),
            cases,
            format,
        ),
    ]
    if report.failure_tag_diffs:
        sections.append(
            _table(
                ("Failure tag", "Baseline count", "Candidate count", "Delta"),
                [
                    (tag.tag, tag.baseline_count, tag.candidate_count, tag.delta)
                    for tag in report.failure_tag_diffs
                ],
                format,
            )
        )
    return "\n\n".join(sections)


def render_gate_result(result: GateResult, format: OutputFormat = "table") -> str:
    if format == "json":
        return result.model_dump_json(indent=2)
    rows = [
        (
            check.rule,
            "PASS" if check.passed else "FAIL",
            check.actual,
            check.threshold,
            check.message,
        )
        for check in result.checks
    ]
    return (
        result.summary
        + "\n\n"
        + _table(
            ("Rule", "Result", "Actual", "Threshold", "Detail"),
            rows,
            format,
        )
    )
