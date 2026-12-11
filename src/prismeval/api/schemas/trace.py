from __future__ import annotations

from pydantic import Field

from prismeval.tracer import SpanPayloadResult, TraceSpanNode, TraceSummary, TraceTree


class TraceSpanResponse(TraceSpanNode):
    pass


class TraceSpanNodeResponse(TraceSpanResponse):
    children: list[TraceSpanNodeResponse] = Field(default_factory=list)


class TraceSummaryResponse(TraceSummary):
    pass


class TrialTraceResponse(TraceTree):
    summary: TraceSummaryResponse
    spans: list[TraceSpanNodeResponse]


class SpanPayloadResponse(SpanPayloadResult):
    pass
