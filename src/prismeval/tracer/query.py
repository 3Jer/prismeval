from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from prismeval.db.enums import SpanStatus, SpanType
from prismeval.db.models import TraceSpan, Trial
from prismeval.errors import ArtifactNotFoundError, NotFoundError
from prismeval.storage.base import ArtifactStore

from .schema import (
    SpanPayloadResult,
    TraceSpanNode,
    TraceSummary,
    TraceTree,
    TraceView,
    compute_cache_hit_rate,
    elapsed_ms,
    integer,
    make_trace_id,
    sum_usage,
)


def _duration(span: TraceSpanNode) -> int:
    if span.latency_ms is not None:
        return span.latency_ms
    return elapsed_ms(span.started_at, span.ended_at) if span.ended_at is not None else 0


def _summarize(spans: Sequence[TraceSpanNode]) -> TraceSummary:
    counts = Counter(span.span_type for span in spans)
    root = next((span for span in spans if span.span_type == SpanType.TRIAL), None)
    if root is not None:
        billable = [root]
    else:
        parents = {span.parent_span_id for span in spans}
        billable = [
            span
            for span in spans
            if span.span_type in (SpanType.LLM_CALL, SpanType.SUBAGENT)
            and span.span_id not in parents
        ]
    usage = sum_usage(billable)
    return TraceSummary(
        total_spans=len(spans),
        turn_count=counts[SpanType.TURN],
        llm_call_count=counts[SpanType.LLM_CALL],
        tool_call_count=counts[SpanType.TOOL_CALL],
        compact_event_count=counts[SpanType.COMPACT_EVENT],
        subagent_count=counts[SpanType.SUBAGENT],
        verifier_count=counts[SpanType.VERIFIER],
        error_span_count=sum(span.status == SpanStatus.ERROR for span in spans),
        duration_ms=sum(_duration(span) for span in billable),
        cache_hit_rate=compute_cache_hit_rate(usage["input_tokens"], usage["cache_read_tokens"]),
        **usage,
    )


def _cycle_members(nodes: dict[str, TraceSpanNode]) -> set[str]:
    checked: set[str] = set()
    cycles: set[str] = set()
    for span_id in nodes:
        path: dict[str, int] = {}
        current = span_id
        while current in nodes and current not in checked and current not in path:
            path[current] = len(path)
            current = nodes[current].parent_span_id
        if current in path:
            cycles.update(node_id for node_id, index in path.items() if index >= path[current])
        checked.update(path)
    return cycles


def build_trace_tree(
    trial_id: UUID,
    spans: Sequence[TraceSpanNode],
    *,
    view: TraceView = "tree",
    span_type: SpanType | None = None,
) -> TraceTree:
    ordered = sorted(
        spans,
        key=lambda span: (
            span.started_at,
            integer(span.attributes.get("prismeval.seq")) or 0,
            span.span_id,
        ),
    )
    result = TraceTree(
        trial_id=trial_id,
        trace_id=make_trace_id(trial_id),
        view=view,
        summary=_summarize(ordered),
        spans=[],
    )
    selected = [
        span.model_copy(update={"children": []})
        for span in ordered
        if span_type is None or span.span_type == span_type
    ]
    if view == "flat" or span_type is not None:
        result.spans = selected
        return result

    by_id = {span.span_id: span for span in selected}
    cycles = _cycle_members(by_id)
    for span in selected:
        parent = by_id.get(span.parent_span_id)
        if parent is None or span.span_id in cycles:
            result.spans.append(span)
        else:
            parent.children.append(span)
    return result


class TraceQueryService:
    def __init__(self, session: AsyncSession, artifact_store: ArtifactStore) -> None:
        self._session = session
        self._artifact_store = artifact_store

    async def get_trial_trace(
        self,
        trial_id: UUID,
        *,
        view: TraceView = "tree",
        span_type: SpanType | None = None,
    ) -> TraceTree:
        await self._require_trial(trial_id)
        records = await self._session.scalars(
            select(TraceSpan).where(TraceSpan.trial_id == trial_id)
        )
        return build_trace_tree(
            trial_id,
            [TraceSpanNode.model_validate(row) for row in records],
            view=view,
            span_type=span_type,
        )

    async def get_span_payload(self, trial_id: UUID, span_id: str) -> SpanPayloadResult:
        await self._require_trial(trial_id)
        span = await self._session.scalar(
            select(TraceSpan).where(TraceSpan.trial_id == trial_id, TraceSpan.span_id == span_id)
        )
        if span is None:
            raise NotFoundError(f"Span {span_id} not found for Trial {trial_id}")
        payload = None
        if span.payload_ref is not None:
            record = await self._artifact_store.read_jsonl_line(span.payload_ref)
            if (
                record.get("schema_version") == 1
                and "span_id" in record
                and record["span_id"] != span_id
            ):
                raise ArtifactNotFoundError(f"Payload not found for Span {span_id}")
            payload = record.get("data", record)
        return SpanPayloadResult(
            trial_id=trial_id,
            span_id=span.span_id,
            span_type=span.span_type,
            payload_ref=span.payload_ref,
            payload=payload,
        )

    async def _require_trial(self, trial_id: UUID) -> None:
        if await self._session.scalar(select(Trial.id).where(Trial.id == trial_id)) is None:
            raise NotFoundError(f"Trial {trial_id} not found")
