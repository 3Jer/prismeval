import { ChevronDown, ChevronRight, FileText } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { formatDurationMs, formatPercent, formatTokens } from "../lib/format";
import { computeTraceTimeBounds, findAncestorSpanIds, flattenTraceSpans } from "../lib/traceLayout";
import { spanTypes, type SpanType, type TraceSpanNode } from "../types/api";
import { StatusBadge } from "./StatusBadge";

const barColors: Record<SpanType, string> = {
  trial: "bg-stone-500",
  turn: "bg-indigo-500",
  llm_call: "bg-blue-500",
  tool_call: "bg-cyan-600",
  compact_event: "bg-amber-500",
  subagent: "bg-violet-500",
  verifier: "bg-emerald-600",
};

export interface EvidenceFocus { spanId: string }

export function SpanWaterfall({
  spans, selectedId, focus, onSelect,
}: {
  spans: TraceSpanNode[];
  selectedId: string | undefined;
  focus: EvidenceFocus | null;
  onSelect: (span: TraceSpanNode) => void;
}) {
  const [collapsedIds, setCollapsedIds] = useState<ReadonlySet<string>>(() => new Set());
  const [spanTypeFilter, setSpanTypeFilter] = useState<SpanType | "all">("all");
  const [errorsOnly, setErrorsOnly] = useState(false);
  const targetedRow = useRef<HTMLTableRowElement>(null);
  const lastScrolled = useRef<EvidenceFocus | null>(null);
  const rows = useMemo(() => flattenTraceSpans(spans, { collapsedIds, spanTypeFilter, errorsOnly }),
    [spans, collapsedIds, spanTypeFilter, errorsOnly]);
  const { totalMs } = useMemo(() => computeTraceTimeBounds(spans), [spans]);

  useEffect(() => {
    if (!focus) return;
    const ancestors = findAncestorSpanIds(spans, focus.spanId);
    setCollapsedIds((current) => new Set([...current].filter((id) => !ancestors.includes(id))));
    setSpanTypeFilter("all");
    setErrorsOnly(false);
  }, [focus, spans]);

  useEffect(() => {
    const row = targetedRow.current;
    if (!focus || !row || lastScrolled.current === focus) return;
    lastScrolled.current = focus;
    row.scrollIntoView({ block: "nearest", inline: "nearest" });
    row.querySelector<HTMLButtonElement>("[data-span-select]")?.focus({ preventScroll: true });
  }, [focus, rows]);

  function toggle(id: string) {
    setCollapsedIds((current) => {
      const next = new Set(current);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  }

  return (
    <section className="panel min-w-0" aria-label="Span waterfall">
      <div className="panel-heading">
        <h2>Span waterfall</h2>
        <div className="flex flex-wrap items-center gap-3">
          <label>
            <span className="sr-only">Span type</span>
            <select className="input w-auto" value={spanTypeFilter}
              onChange={(event) => setSpanTypeFilter(event.target.value as SpanType | "all")}>
              <option value="all">All span types</option>
              {spanTypes.map((type) => <option key={type} value={type}>{type.replaceAll("_", " ")}</option>)}
            </select>
          </label>
          <label className="flex items-center gap-2 text-xs">
            <input type="checkbox" checked={errorsOnly} onChange={(event) => setErrorsOnly(event.target.checked)} />
            Errors only
          </label>
        </div>
      </div>
      {!spans.length && <p className="muted p-5">No trace spans were recorded for this trial.</p>}
      {spans.length > 0 && !rows.length && <p className="muted p-5">No spans match the selected filters.</p>}
      {rows.length > 0 && (
        <div className="max-h-[38rem] overflow-auto">
          <table className="data-table min-w-[690px] table-fixed">
            <thead className="sticky top-0 z-10">
              <tr>
                <th scope="col" className="w-[37%]">Operation</th>
                <th scope="col" className="w-[28%]">
                  <span className="flex justify-between gap-2">
                    <span>Timeline</span><span className="metric">0 → {formatDurationMs(totalMs)}</span>
                  </span>
                </th>
                <th scope="col" className="w-[13%]">Latency</th>
                <th scope="col" className="w-[13%]" title="Input / output tokens">Tokens</th>
                <th scope="col" className="w-[9%]">Cache</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(({ span, depth, hasChildren, isCollapsed, offsetPct, widthPct }) => {
                const selected = selectedId === span.span_id;
                const cacheRate = span.input_tokens > 0
                  ? Math.min(1, span.cache_read_tokens / span.input_tokens) : null;
                return (
                  <tr key={span.span_id}
                    ref={focus?.spanId === span.span_id ? targetedRow : undefined}
                    className={selected ? "bg-emerald-50" : "hover:bg-stone-50"}>
                    <td className="!py-2">
                      <div className="flex min-w-0 items-start gap-1.5" style={{ paddingLeft: Math.min(depth, 10) * 12 }}>
                        {hasChildren ? (
                          <button
                            className="mt-1 shrink-0 rounded p-0.5 hover:bg-stone-200"
                            aria-label={`${isCollapsed ? "Expand" : "Collapse"} ${span.name}`}
                            aria-expanded={!isCollapsed} onClick={() => toggle(span.span_id)}>
                            {isCollapsed ? <ChevronRight size={14} aria-hidden /> : <ChevronDown size={14} aria-hidden />}
                          </button>
                        ) : <span className="w-[18px] shrink-0" />}
                        <button
                          className="min-w-0 flex-1 rounded p-0.5 text-left"
                          aria-pressed={selected}
                          data-span-select
                          onClick={() => onSelect(span)}
                          title={span.name}
                        >
                          <span className="flex items-center gap-1.5">
                            <span className="truncate font-medium">{span.name}</span>
                            {span.has_payload && <FileText aria-label="Payload available" size={13} className="shrink-0 text-accent" />}
                          </span>
                          <span className="mt-1 flex flex-wrap items-center gap-1">
                            <StatusBadge status={span.span_type} />
                            {span.status === "error" && <StatusBadge status="error" />}
                          </span>
                        </button>
                      </div>
                    </td>
                    <td className="!align-middle">
                      <div className="relative h-3 rounded bg-[repeating-linear-gradient(to_right,#f5f5f4_0%,#f5f5f4_calc(25%_-_1px),#e7e5e4_calc(25%_-_1px),#e7e5e4_25%)]"
                        title={`+${formatDurationMs(totalMs * offsetPct / 100)}`}>
                        <div className={`absolute inset-y-0 rounded-sm ${barColors[span.span_type]}`}
                          style={{ left: `${offsetPct}%`, width: `${widthPct}%` }} />
                      </div>
                    </td>
                    <td className="metric whitespace-nowrap !align-middle text-xs">{formatDurationMs(span.latency_ms)}</td>
                    <td className="metric whitespace-nowrap !align-middle text-xs"
                      title={`${span.input_tokens} input / ${span.output_tokens} output · ${span.cache_read_tokens} cached`}>
                      {formatTokens(span.input_tokens)} / {formatTokens(span.output_tokens)}
                    </td>
                    <td className="metric whitespace-nowrap !align-middle text-xs">{formatPercent(cacheRate)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
