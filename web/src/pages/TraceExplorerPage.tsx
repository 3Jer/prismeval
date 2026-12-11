import { ArrowLeft } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { GradeAttributionPanel } from "../components/GradeAttributionPanel";
import { SpanPayloadPanel } from "../components/SpanPayloadPanel";
import { SpanWaterfall, type EvidenceFocus } from "../components/SpanWaterfall";
import { StatusBadge } from "../components/StatusBadge";
import { errorMessage, getTrial, getTrialGrades, getTrialTrace } from "../lib/api";
import { formatCostUsd, formatDurationMs, formatPercent, formatTokens } from "../lib/format";
import type { TraceSpanNode, TrialGradesResponse, TrialResponse, TrialTraceResponse } from "../types/api";

interface Resource<T> { data?: T; error?: string }

export function TraceExplorerPage() {
  const { trialId } = useParams();
  return trialId ? <TraceExplorer key={trialId} trialId={trialId} /> : null;
}

function TraceExplorer({ trialId }: { trialId: string }) {
  const [trial, setTrial] = useState<Resource<TrialResponse>>({});
  const [trace, setTrace] = useState<Resource<TrialTraceResponse>>({});
  const [grades, setGrades] = useState<Resource<TrialGradesResponse>>({});
  const [selected, setSelected] = useState<TraceSpanNode>();
  const [focus, setFocus] = useState<EvidenceFocus | null>(null);
  const [evidenceError, setEvidenceError] = useState("");

  const byId = useMemo(() => {
    const map = new Map<string, TraceSpanNode>();
    const stack = [...(trace.data?.spans ?? [])];
    while (stack.length) {
      const node = stack.pop()!;
      map.set(node.span_id, node);
      for (const child of node.children) stack.push(child);
    }
    return map;
  }, [trace.data]);

  useEffect(() => {
    const controller = new AbortController();
    function load<T>(result: Promise<T>, setResource: (value: Resource<T>) => void) {
      void result.then(
        (data) => { if (!controller.signal.aborted) setResource({ data }); },
        (error: unknown) => { if (!controller.signal.aborted) setResource({ error: errorMessage(error) }); },
      );
    }
    load(getTrial(trialId, controller.signal), setTrial);
    load(getTrialTrace(trialId, controller.signal), setTrace);
    load(getTrialGrades(trialId, controller.signal), setGrades);
    return () => controller.abort();
  }, [trialId]);

  function openEvidence(spanId: string) {
    const node = byId.get(spanId);
    if (!node) {
      setEvidenceError(trace.data ? `Evidence span ${spanId} is missing from this trace.`
        : "The trace is unavailable. Open the evidence after the trace loads.");
      return;
    }
    setEvidenceError("");
    setSelected(node);
    setFocus({ spanId });
  }

  const summary = trace.data?.summary;

  return (
    <div className="grid gap-5">
      <header>
        <Link className="text-link mb-3 inline-flex items-center gap-1.5 text-xs"
          to={trial.data ? `/runs/${trial.data.run_id}` : "/runs"}>
          <ArrowLeft size={15} aria-hidden /> {trial.data ? "Back to run" : "Back to runs"}
        </Link>
        <div className="flex flex-wrap items-center gap-3">
          <h1>Trace Explorer</h1>
          {trial.data && <StatusBadge status={trial.data.status} />}
        </div>
        <p className="metric muted mt-2 break-all text-xs">{trialId}</p>
      </header>
      {trial.error && <p className="notice notice-error" role="alert">Trial: {trial.error}</p>}
      {!trial.data && !trial.error && <p className="notice" role="status">Loading trial details…</p>}
      {trial.data?.error_message && (
        <p className="notice notice-error whitespace-pre-wrap break-words" role="alert">
          {trial.data.error_type && <strong>{trial.data.error_type} · </strong>}{trial.data.error_message}
        </p>
      )}
      {summary && (
        <dl className="grid grid-cols-2 gap-3 md:grid-cols-5" aria-label="Trace metrics">
          {[
            ["Spans / Errors", `${summary.total_spans} / ${summary.error_span_count}`],
            ["Duration", formatDurationMs(summary.duration_ms)],
            ["Input / Output", `${formatTokens(summary.input_tokens)} / ${formatTokens(summary.output_tokens)}`],
            ["Cache hit rate", formatPercent(summary.cache_hit_rate)],
            ["Cost", formatCostUsd(summary.cost_usd)],
          ].map(([label, value]) => (
            <div className="panel p-4" key={label}>
              <dt className="muted text-xs font-medium">{label}</dt>
              <dd className="metric mt-1.5 break-words text-lg font-semibold">{value}</dd>
            </div>
          ))}
        </dl>
      )}
      {trace.error && <p className="notice notice-error" role="alert">Trace: {trace.error}</p>}
      {!trace.data && !trace.error && <p className="notice" role="status">Loading trace spans…</p>}
      {trace.data && (
        <div className={`grid items-start gap-4 ${selected ? "xl:grid-cols-[minmax(0,1fr)_340px]" : ""}`}>
          <SpanWaterfall spans={trace.data.spans} selectedId={selected?.span_id} focus={focus}
            onSelect={(span) => { setSelected(span); setFocus(null); }} />
          <SpanPayloadPanel trialId={trialId} span={selected} onClose={() => { setSelected(undefined); setFocus(null); }} />
        </div>
      )}
      {grades.error && <p className="notice notice-error" role="alert">Grades: {grades.error}</p>}
      {!grades.data && !grades.error && <p className="notice" role="status">Loading grades…</p>}
      {evidenceError && <p className="notice notice-warning" role="status">{evidenceError}</p>}
      {(grades.data || (grades.error && trial.data?.status === "succeeded")) && (
        <GradeAttributionPanel trial={trial.data} grades={grades.data} onEvidence={openEvidence}
          onRegraded={(data) => { setGrades({ data }); setEvidenceError(""); }} />
      )}
    </div>
  );
}
