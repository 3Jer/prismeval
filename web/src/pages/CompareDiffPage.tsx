import { ArrowDownUp, ArrowUpRight } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { GateCheckPanel } from "../components/GateCheckPanel";
import { StatusBadge } from "../components/StatusBadge";
import { ApiError, errorMessage, getRunDiff, listRuns } from "../lib/api";
import {
  classifyDeltaPolarity,
  formatCostUsd,
  formatDurationMs,
  formatPercent,
  formatSignedDelta,
  type DeltaKind,
} from "../lib/format";
import {
  caseDiffStatuses,
  type CaseDiffStatus,
  type EvalRunResponse,
  type MetricDiff,
  type PassMode,
  type RunDiffReport,
} from "../types/api";

const deltaStyles = {
  good: "text-emerald-800",
  bad: "text-red-800",
  neutral: "text-stone-600",
};

const metricDefinitions = [
  { key: "pass_at_1", label: "Pass@1", kind: "percent", higherIsBetter: true },
  { key: "pass_at_k", label: "Pass@k", kind: "percent", higherIsBetter: true },
  { key: "pass_pow_k", label: "Pass^k", kind: "percent", higherIsBetter: true },
  { key: "avg_cost_usd", label: "Avg Cost", kind: "cost", higherIsBetter: false },
  { key: "avg_duration_ms", label: "Avg Latency", kind: "duration", higherIsBetter: false },
  { key: "cache_hit_rate", label: "Cache Hit Rate", kind: "percent", higherIsBetter: true },
] as const;

const valueFormats = { percent: formatPercent, cost: formatCostUsd, duration: formatDurationMs };
const caseLabels: Record<CaseDiffStatus | "all", string> = {
  all: "All cases",
  regression: "Regression",
  improvement: "Improvement",
  unchanged_fail: "Unchanged fail",
  unchanged_pass: "Unchanged pass",
};

export function CompareDiffPage() {
  const [query, setQuery] = useSearchParams();
  const baseline = query.get("baseline") ?? "";
  const candidate = query.get("candidate") ?? "";
  const mode: PassMode = query.get("pass_mode") === "outcome" ? "outcome" : "overall";
  const [runs, setRuns] = useState<EvalRunResponse[]>();
  const [listError, setListError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    void listRuns(controller.signal).then(
      (items) => { if (!controller.signal.aborted) setRuns(items); },
      (error: unknown) => { if (!controller.signal.aborted) setListError(errorMessage(error)); },
    );
    return () => controller.abort();
  }, []);

  function update(next: { baseline?: string; candidate?: string; pass_mode?: PassMode }) {
    const params = new URLSearchParams(query);
    for (const [key, value] of Object.entries({ baseline, candidate, pass_mode: mode, ...next })) {
      if (value) params.set(key, value);
      else params.delete(key);
    }
    setQuery(params);
  }

  return (
    <div className="grid gap-5">
      <header>
        <h1>A/B Diff Report</h1>
        <p className="muted mt-2">Compare evaluations across matched cases and inspect regressions.</p>
      </header>
      <section className="panel px-5 py-4" aria-label="Comparison settings">
        <div className="grid items-end gap-3 sm:grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)] lg:grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)_10rem]">
          <RunSelect label="Baseline" value={baseline} runs={runs} onChange={(value) => update({ baseline: value })} />
          <button className="button sm:h-[38px]" onClick={() => update({ baseline: candidate, candidate: baseline })}
            disabled={!baseline && !candidate} aria-label="Swap baseline and candidate" title="Swap baseline and candidate">
            <ArrowDownUp size={17} aria-hidden className="sm:rotate-90" /><span className="sm:sr-only">Swap</span>
          </button>
          <RunSelect label="Candidate" value={candidate} runs={runs} onChange={(value) => update({ candidate: value })} />
          <label className="label">Pass mode
            <select className="input" value={mode} onChange={(event) => update({ pass_mode: event.target.value as PassMode })}>
              <option value="overall">Overall</option>
              <option value="outcome">Outcome</option>
            </select>
          </label>
        </div>
        {listError && <p className="notice notice-error mt-3" role="alert">{listError}</p>}
        {!runs && !listError && <p className="muted mt-3 text-xs" role="status">Loading runs…</p>}
        {runs?.length === 0 && (
          <p className="muted mt-3">No recent runs are available. <Link className="text-link" to="/runs">Open Runs</Link> to launch an evaluation.</p>
        )}
      </section>
      {baseline && candidate ? (
        <Comparison key={JSON.stringify([baseline, candidate, mode])} baseline={baseline} candidate={candidate} mode={mode} />
      ) : (
        <p className="notice">Choose a baseline and candidate run to load the comparison.</p>
      )}
    </div>
  );
}

function RunSelect({
  label, value, runs, onChange,
}: {
  label: string;
  value: string;
  runs: EvalRunResponse[] | undefined;
  onChange: (value: string) => void;
}) {
  return (
    <label className="label min-w-0">
      {label}
      <select className="input min-w-0" value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">Select a run</option>
        {value && !runs?.some((run) => run.id === value) && <option value={value}>{value}</option>}
        {runs?.map((run) => <option key={run.id} value={run.id}>
          {run.name} · {run.agent_name}@{run.agent_version}
        </option>)}
      </select>
    </label>
  );
}

function Comparison({ baseline, candidate, mode }: { baseline: string; candidate: string; mode: PassMode }) {
  const [report, setReport] = useState<RunDiffReport>();
  const [error, setError] = useState<{ message: string; noOverlap: boolean }>();
  const [filter, setFilter] = useState<CaseDiffStatus | "all">("all");

  useEffect(() => {
    const controller = new AbortController();
    void getRunDiff(baseline, candidate, mode, controller.signal).then(
      (data) => { if (!controller.signal.aborted) setReport(data); },
      (failure: unknown) => {
        if (controller.signal.aborted) return;
        const message = errorMessage(failure);
        setError({ message, noOverlap: failure instanceof ApiError && failure.status === 422 && message.includes("do not overlap") });
      },
    );
    return () => controller.abort();
  }, [baseline, candidate, mode]);

  if (error) return (
    <p className="notice notice-error" role="alert">
      {error.noOverlap ? "These runs have no overlapping cases. Select runs that share case external IDs." : error.message}
    </p>
  );
  if (!report) return <p className="notice" role="status">Loading comparison…</p>;

  const cases = report.cases.filter((item) => filter === "all" || item.status === filter)
    .sort((a, b) => Number(b.status === "regression") - Number(a.status === "regression"));
  const caseCounts = {
    all: report.matched_case_count,
    regression: report.regression_count,
    improvement: report.improvement_count,
    unchanged_fail: report.unchanged_fail_count,
    unchanged_pass: report.unchanged_pass_count,
  };

  return (
    <>
      <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-sm">
        <p className="min-w-0 break-words"><span className="muted">Baseline</span> <strong>{report.baseline_label}</strong></p>
        <p className="min-w-0 break-words"><span className="muted">Candidate</span> <strong>{report.candidate_label}</strong></p>
        <span className="metric muted text-xs">{report.matched_case_count} matched cases · k={report.effective_k}</span>
      </div>
      {report.low_sample_warning && (
        <p className="notice notice-warning">Small sample: fewer than five cases matched. Interpret confidence intervals with care.</p>
      )}
      {(!report.baseline_is_complete || !report.candidate_is_complete) && (
        <p className="notice notice-warning">
          {report.baseline_is_complete ? "The candidate run is" : report.candidate_is_complete
            ? "The baseline run is" : "Both runs are"} incomplete. Comparison results may change as trials finish.
        </p>
      )}
      {(report.baseline_only_cases.length > 0 || report.candidate_only_cases.length > 0) && (
        <p className="muted text-xs">
          Unmatched cases · <span className="metric">{report.baseline_only_cases.length}</span> baseline only ·{" "}
          <span className="metric">{report.candidate_only_cases.length}</span> candidate only
        </p>
      )}
      <section aria-label="Metric comparison" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {metricDefinitions.map(({ key, ...definition }) => (
          <MetricCard key={key} {...definition} metric={report[key]} />
        ))}
      </section>
      <section className="panel overflow-hidden">
        <div className="panel-heading"><h2>Failure tag changes</h2></div>
        {report.failure_tag_diffs.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="data-table">
              <thead><tr><th scope="col">Failure tag</th><th scope="col">Baseline</th><th scope="col">Candidate</th><th scope="col">Change</th></tr></thead>
              <tbody>{report.failure_tag_diffs.map((item) => (
                <tr key={item.tag}>
                  <td className="font-medium">{item.tag}</td>
                  <td className="metric">{item.baseline_count}</td>
                  <td className="metric">{item.candidate_count}</td>
                  <td className={`metric ${deltaStyles[classifyDeltaPolarity(item.delta, false)]}`}>
                    {formatSignedDelta(item.delta, "number")}
                  </td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        ) : <p className="muted px-5 py-4">No failure tags were recorded in the matched cases.</p>}
      </section>
      <section className="panel overflow-hidden">
        <div className="panel-heading">
          <h2>Case comparison</h2>
          <label className="flex items-center gap-2 text-xs font-medium">
            Show
            <select className="input w-auto" value={filter} onChange={(event) => setFilter(event.target.value as CaseDiffStatus | "all")}>
              {(["all", ...caseDiffStatuses] as const).map((status) => (
                <option value={status} key={status}>{caseLabels[status]} ({caseCounts[status]})</option>
              ))}
            </select>
          </label>
        </div>
        {cases.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="data-table min-w-[740px]">
              <thead><tr>
                <th scope="col">Case</th><th scope="col">Result</th><th scope="col">Baseline pass</th>
                <th scope="col">Candidate pass</th><th scope="col">Change</th><th scope="col">Traces</th>
              </tr></thead>
              <tbody>{cases.map((item) => (
                <tr key={item.case_external_id} className={item.status === "regression" ? "bg-red-50" : undefined}>
                  <td>
                    <p className="font-medium">{item.case_title}</p>
                    <p className="metric muted break-all text-xs">{item.case_external_id}</p>
                  </td>
                  <td><div className="flex flex-wrap gap-1">
                    <StatusBadge status={item.status} />
                    {item.new_safety_violation && <StatusBadge status="new_safety" />}
                  </div></td>
                  <td className="metric whitespace-nowrap">{formatPercent(item.baseline_pass_rate)}</td>
                  <td className="metric whitespace-nowrap">{formatPercent(item.candidate_pass_rate)}</td>
                  <td className={`metric whitespace-nowrap ${deltaStyles[classifyDeltaPolarity(item.delta_pass_rate, true)]}`}>
                    {formatSignedDelta(item.delta_pass_rate, "percent")}
                  </td>
                  <td><div className="flex flex-wrap gap-x-3 gap-y-1 whitespace-nowrap text-xs">
                    <TraceLink id={item.baseline_trial_id} label="Baseline Trace" />
                    <TraceLink id={item.candidate_trial_id} label="Candidate Trace" />
                  </div></td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        ) : <p className="muted px-5 py-4">No cases match this filter.</p>}
      </section>
      <GateCheckPanel baseline={baseline} candidate={candidate} mode={mode} />
    </>
  );
}

function TraceLink({ id, label }: { id: string | null; label: string }) {
  return id ? <Link className="text-link inline-flex items-center gap-1" to={`/trials/${id}`}>
    {label} <ArrowUpRight size={13} aria-hidden />
  </Link> : <span className="muted" title="No representative trial">{label} —</span>;
}

function MetricCard({
  label, kind, higherIsBetter, metric,
}: {
  label: string;
  kind: Exclude<DeltaKind, "number">;
  higherIsBetter: boolean;
  metric: MetricDiff;
}) {
  const fmt = valueFormats[kind];
  const tone = classifyDeltaPolarity(metric.delta, higherIsBetter);
  return (
    <article className="panel min-w-0 p-4">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold">{label}</h3>
        {metric.ci?.is_significant && (
          <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${deltaStyles[tone]} ${
            tone === "good" ? "bg-emerald-100" : tone === "bad" ? "bg-red-100" : "bg-stone-100"
          }`}>Significant</span>
        )}
      </header>
      <dl className="my-3 grid grid-cols-3 gap-2">
        <div><dt className="muted text-xs">Baseline</dt><dd className="metric mt-1 break-words text-base">{fmt(metric.baseline)}</dd></div>
        <div><dt className="muted text-xs">Candidate</dt><dd className="metric mt-1 break-words text-base font-semibold">{fmt(metric.candidate)}</dd></div>
        <div><dt className="muted text-xs">Change</dt><dd className={`metric mt-1 break-words text-base font-semibold ${deltaStyles[tone]}`}>
          {formatSignedDelta(metric.delta, kind)}
        </dd></div>
      </dl>
      <p className="muted border-t border-stone-200 pt-2.5 text-xs">
        {formatPercent(metric.ci?.confidence ?? 0.95, 0)} Bootstrap CI{" "}
        <span className="metric">
          {metric.ci ? `[${formatSignedDelta(metric.ci.ci_low, kind)}, ${formatSignedDelta(metric.ci.ci_high, kind)}]` : "—"}
        </span>
      </p>
    </article>
  );
}
