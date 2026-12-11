from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from prismeval.db.enums import SpanStatus, SpanType


def test_tree_sorting_cycles_orphans_and_summary() -> None:
    from prismeval.tracer.query import build_trace_tree
    from prismeval.tracer.schema import TraceSpanNode

    trial_id = uuid4()

    def span(
        number: int,
        kind: SpanType,
        parent: int | None = None,
        seq: int = 0,
        tokens: int = 0,
        status: SpanStatus = SpanStatus.OK,
    ) -> TraceSpanNode:
        return TraceSpanNode(
            id=uuid4(),
            trial_id=trial_id,
            trace_id=trial_id.hex,
            span_id=f"{number:016x}",
            parent_span_id=f"{parent:016x}" if parent is not None else None,
            span_type=kind,
            name=kind.value,
            status=status,
            input_tokens=tokens,
            cache_read_tokens=tokens // 2,
            latency_ms=10,
            cost_usd=Decimal("0.001000"),
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
            attributes={"prismeval.seq": seq},
        )

    root = span(1, SpanType.TRIAL, tokens=12)
    turn = span(2, SpanType.TURN, 1, tokens=12)
    late = span(3, SpanType.LLM_CALL, 2, seq=2, tokens=7)
    early = span(4, SpanType.LLM_CALL, 2, seq=1, tokens=5)
    orphan = span(5, SpanType.TOOL_CALL, 99, status=SpanStatus.ERROR)
    cycle_a = span(6, SpanType.COMPACT_EVENT, 7)
    cycle_b = span(7, SpanType.SUBAGENT, 6)
    nodes = [late, orphan, root, cycle_a, early, turn, cycle_b]

    tree = build_trace_tree(trial_id, nodes)
    assert tree.spans[0].children[0].span_id == turn.span_id
    assert [child.span_id for child in tree.spans[0].children[0].children] == [
        early.span_id,
        late.span_id,
    ]
    assert orphan.span_id in {node.span_id for node in tree.spans}

    def flatten(children: list[TraceSpanNode]) -> list[str]:
        return [value for child in children for value in [child.span_id, *flatten(child.children)]]

    assert sorted(flatten(tree.spans)) == sorted(node.span_id for node in nodes)
    assert tree.summary.input_tokens == 12
    assert tree.summary.cost_usd == Decimal("0.001000")
    assert tree.summary.cache_hit_rate == 0.5
    assert tree.summary.error_span_count == 1

    filtered = build_trace_tree(trial_id, nodes, span_type=SpanType.LLM_CALL)
    assert filtered.summary == tree.summary
    assert [node.span_id for node in filtered.spans] == [early.span_id, late.span_id]
    assert all(not node.children for node in filtered.spans)
    assert build_trace_tree(trial_id, nodes, view="flat").summary == tree.summary
    assert build_trace_tree(trial_id, [turn, early, late]).summary.input_tokens == 12
    assert build_trace_tree(trial_id, []).summary.total_spans == 0
    assert "cold_payload" not in tree.model_dump_json()
