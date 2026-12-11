import { describe, expect, it } from "vitest";
import type { SpanType, TraceSpanNode } from "../../types/api";
import {
  computeTraceTimeBounds,
  findAncestorSpanIds,
  flattenTraceSpans,
} from "../traceLayout";

const epoch = Date.UTC(2026, 0, 1);
const at = (ms: number) => new Date(epoch + ms).toISOString();

function span(
  id: string,
  span_type: SpanType,
  start: number,
  duration: number,
  parent_span_id: string | null,
  children: TraceSpanNode[] = [],
  status: TraceSpanNode["status"] = "ok",
): TraceSpanNode {
  return {
    id, span_id: id, parent_span_id, span_type, status, name: id, trace_id: "trace",
    trial_id: "trial", started_at: at(start), ended_at: at(start + duration), latency_ms: duration,
    model: null, tool_name: null, attributes: {}, children,
    input_tokens: 0, output_tokens: 0, cache_read_tokens: 0, cache_write_tokens: 0,
    cost_usd: "0", payload_ref: null, has_payload: false,
  };
}

const tree = [
  span("root", "trial", 0, 1000, null, [
    span("turn", "turn", 100, 700, "root", [
      span("answer", "llm_call", 100, 250, "turn"),
      span("evidence", "tool_call", 500, 250, "turn", [], "error"),
    ]),
    span("verify", "verifier", 1000, 0, "root"),
  ]),
];

const defaults = {
  collapsedIds: new Set<string>(),
  spanTypeFilter: "all",
  errorsOnly: false,
} as const;

describe("trace layout", () => {
  it("uses the outer bounds of the root spans and handles an empty trace", () => {
    expect(computeTraceTimeBounds([...tree, span("next", "trial", 1200, 400, null)]))
      .toEqual({ startMs: epoch, endMs: epoch + 1600, totalMs: 1600 });
    expect(computeTraceTimeBounds([])).toEqual({ startMs: 0, endMs: 0, totalMs: 0 });
  });

  it("flattens the hierarchy in display order with stable nesting depths", () => {
    expect(flattenTraceSpans(tree, defaults).map(({ span, depth }) => [span.span_id, depth]))
      .toEqual([["root", 0], ["turn", 1], ["answer", 2], ["evidence", 2], ["verify", 1]]);
  });

  it("hides descendants under collapsed nodes", () => {
    const rows = flattenTraceSpans(tree, { ...defaults, collapsedIds: new Set(["turn"]) });
    expect(rows.map(({ span }) => span.span_id)).toEqual(["root", "turn", "verify"]);
    expect(rows[1]).toMatchObject({ isCollapsed: true, hasChildren: true });
  });

  it("retains the ancestor chain of a matching span type", () => {
    const rows = flattenTraceSpans(tree, { ...defaults, spanTypeFilter: "llm_call" });
    expect(rows.map(({ span }) => span.span_id)).toEqual(["root", "turn", "answer"]);
  });

  it("retains ancestors of errors and intersects both filters", () => {
    expect(flattenTraceSpans(tree, { ...defaults, errorsOnly: true }).map(({ span }) => span.span_id))
      .toEqual(["root", "turn", "evidence"]);
    expect(flattenTraceSpans(tree, { ...defaults, spanTypeFilter: "llm_call", errorsOnly: true }))
      .toEqual([]);
  });

  it("scales offsets and widths to the roots even when filtered", () => {
    const rows = flattenTraceSpans(tree, { ...defaults, spanTypeFilter: "tool_call" });
    expect(rows[0]).toMatchObject({ offsetPct: 0, widthPct: 100 });
    expect(rows[2]).toMatchObject({ offsetPct: 50, widthPct: 25 });
  });

  it("keeps zero-duration and clipped spans inside the time axis", () => {
    const rows = flattenTraceSpans([
      span("root", "trial", 0, 1000, null, [
        span("late", "verifier", 1000, 0, "root"),
        span("overrun", "tool_call", 900, 300, "root"),
        span("early", "tool_call", -300, 500, "root"),
      ]),
    ], defaults);
    expect(rows[1]).toMatchObject({ offsetPct: 99.2, widthPct: 0.8 });
    expect(rows[2]).toMatchObject({ offsetPct: 90, widthPct: 10 });
    expect(rows[3]).toMatchObject({ offsetPct: 0, widthPct: 20 });
    for (const row of rows) {
      expect(row.offsetPct).toBeGreaterThanOrEqual(0);
      expect(row.widthPct).toBeGreaterThanOrEqual(0.8);
      expect(row.offsetPct + row.widthPct).toBeLessThanOrEqual(100);
    }
    expect(flattenTraceSpans([span("zero", "trial", 0, 0, null)], defaults)[0])
      .toMatchObject({ offsetPct: 0, widthPct: 0.8 });
  });

  it("finds all ancestors so a deeply nested evidence span can be revealed", () => {
    const collapsedIds = new Set(["root", "turn"]);
    expect(findAncestorSpanIds(tree, "evidence")).toEqual(["root", "turn"]);
    for (const id of findAncestorSpanIds(tree, "evidence")) collapsedIds.delete(id);
    expect(flattenTraceSpans(tree, { ...defaults, collapsedIds }).map(({ span }) => span.span_id))
      .toContain("evidence");
    expect(findAncestorSpanIds(tree, "root")).toEqual([]);
    expect(findAncestorSpanIds(tree, "unknown")).toEqual([]);
  });
});
