import type { SpanType, TraceSpanNode } from "../types/api";

const minWidthPct = 0.8;

export interface FlattenedSpanRow {
  span: TraceSpanNode;
  depth: number;
  hasChildren: boolean;
  isCollapsed: boolean;
  offsetPct: number;
  widthPct: number;
}

interface LayoutOptions {
  collapsedIds: ReadonlySet<string>;
  spanTypeFilter: SpanType | "all";
  errorsOnly: boolean;
}

function spanTimes(span: TraceSpanNode) {
  const start = Date.parse(span.started_at);
  const end = span.ended_at ? Date.parse(span.ended_at) : NaN;
  return { start, end: Number.isFinite(end) ? Math.max(start, end) : start + (span.latency_ms ?? 0) };
}

export function computeTraceTimeBounds(spans: TraceSpanNode[]) {
  let startMs = Infinity;
  let endMs = -Infinity;
  for (const span of spans) {
    const { start, end } = spanTimes(span);
    if (!Number.isFinite(start)) continue;
    startMs = Math.min(startMs, start);
    endMs = Math.max(endMs, end);
  }
  if (!Number.isFinite(startMs)) return { startMs: 0, endMs: 0, totalMs: 0 };
  return { startMs, endMs, totalMs: endMs - startMs };
}

export function flattenTraceSpans(spans: TraceSpanNode[], options: LayoutOptions): FlattenedSpanRow[] {
  const { startMs, totalMs } = computeTraceTimeBounds(spans);
  const { collapsedIds, spanTypeFilter, errorsOnly } = options;
  const visible = new Set<string>();

  function markVisible(span: TraceSpanNode): boolean {
    const matches = (spanTypeFilter === "all" || span.span_type === spanTypeFilter)
      && (!errorsOnly || span.status === "error");
    let childMatches = false;
    for (const child of span.children) {
      if (markVisible(child)) childMatches = true;
    }
    if (matches || childMatches) visible.add(span.span_id);
    return matches || childMatches;
  }

  const clampPct = (value: number) => Math.max(0, Math.min(100, value));
  const rows: FlattenedSpanRow[] = [];

  function visit(nodes: TraceSpanNode[], depth: number) {
    for (const span of nodes) {
      if (!visible.has(span.span_id)) continue;
      const { start, end } = spanTimes(span);
      const timed = totalMs > 0 && Number.isFinite(start);
      const offset = timed ? clampPct(((start - startMs) / totalMs) * 100) : 0;
      const finish = timed ? clampPct(((end - startMs) / totalMs) * 100) : 0;
      const widthPct = Math.max(minWidthPct, finish - offset);
      const hasChildren = span.children.some((child) => visible.has(child.span_id));
      const isCollapsed = hasChildren && collapsedIds.has(span.span_id);
      rows.push({ span, depth, hasChildren, isCollapsed, offsetPct: Math.min(offset, 100 - widthPct), widthPct });
      if (hasChildren && !isCollapsed) visit(span.children, depth + 1);
    }
  }

  spans.forEach(markVisible);
  visit(spans, 0);
  return rows;
}

export function findAncestorSpanIds(spans: TraceSpanNode[], targetSpanId: string): string[] {
  const path: string[] = [];
  function find(nodes: TraceSpanNode[]): boolean {
    for (const span of nodes) {
      if (span.span_id === targetSpanId) return true;
      path.push(span.span_id);
      if (find(span.children)) return true;
      path.pop();
    }
    return false;
  }
  find(spans);
  return path;
}
