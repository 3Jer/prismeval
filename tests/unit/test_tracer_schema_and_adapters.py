from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from prismeval.db.enums import RunnerType, SpanStatus, SpanType
from prismeval.storage.local import LocalArtifactStore


def request_for_trace():
    from prismeval.tracer.schema import TraceIngestRequest

    return TraceIngestRequest(
        trial_id=uuid4(),
        run_id=uuid4(),
        attempt=1,
        artifact_prefix="trial",
        runner_type=RunnerType.HARBOR,
        prompt="fallback instruction",
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def test_ids_cache_and_span_normalization() -> None:
    from prismeval.tracer.schema import (
        SpanRecord,
        compute_cache_hit_rate,
        make_span_id,
        make_trace_id,
    )

    request = request_for_trace()
    trace = make_trace_id(request.trial_id)
    span = make_span_id(request.trial_id, 1, 0, "trial")
    assert trace == request.trial_id.hex and len(trace) == 32
    assert span == make_span_id(request.trial_id, 1, 0, "trial") and len(span) == 16
    assert span != make_span_id(request.trial_id, 2, 0, "trial")
    assert compute_cache_hit_rate(0, 3) is None
    assert compute_cache_hit_rate(3, 1) == 0.3333
    assert compute_cache_hit_rate(3, 5) == 1.0
    assert compute_cache_hit_rate(3, -1) == 0.0
    record = SpanRecord(
        trace_id=trace,
        span_id=span,
        span_type=SpanType.TRIAL,
        name="x" * 300,
        model="m" * 200,
        tool_name="t" * 200,
        started_at=datetime(2026, 1, 1),
        cost_usd=Decimal("0.1234567"),
    )
    assert (len(record.name), len(record.model), len(record.tool_name)) == (256, 128, 128)
    assert record.cost_usd == Decimal("0.123457")
    assert record.started_at.tzinfo == UTC


def test_atif_usage_dispatch_extensions_and_payload() -> None:
    from prismeval.tracer.atif_adapter import parse_atif_to_spans

    spans = parse_atif_to_spans(
        {
            "schema_version": "ATIF-v1.8",
            "steps": [
                {"source": "user", "step_id": 1, "message": "private instruction"},
                {
                    "source": "agent",
                    "step_id": 2,
                    "model_name": "demo",
                    "reasoning_content": "private reasoning",
                    "message": "checking",
                    "metrics": {"prompt_tokens": 100, "completion_tokens": 10, "cached_tokens": 25},
                },
                {
                    "source": "agent",
                    "step_id": 3,
                    "llm_call_count": 0,
                    "tool_calls": [
                        {"tool_call_id": "t", "function_name": "lookup", "arguments": {"q": "foo"}}
                    ],
                    "observation": {
                        "results": [
                            {
                                "source_call_id": "t",
                                "content": "private output",
                                "extra": {"is_error": True},
                                "subagent_trajectory_ref": [
                                    {"trajectory_id": "embedded", "session_id": "info"},
                                    {"trajectory_path": "relative.json"},
                                    "legacy.json",
                                ],
                            }
                        ]
                    },
                },
                {"source": "agent", "step_id": 4, "llm_call_count": 0, "message": "done"},
            ],
            "extra": {
                "events": [
                    {"type": "compact_event", "turn": 1, "summary": "private compact"},
                    {"type": "subagent", "turn": 1, "usage": {"input_tokens": 20}},
                ]
            },
        },
        request_for_trace(),
        verifier={"reward_valid": True, "primary_reward": 0, "stdout": "private log"},
        patch_diff="é" * 140000,
        event_latencies={1: 8},
    )
    root, *children = spans
    calls = [span for span in children if span.span_type == SpanType.LLM_CALL]
    assert len(calls) == 1 and calls[0].latency_ms == 8
    assert calls[0].cold_payload["reasoning"] == "private reasoning"
    assert root.input_tokens == 120 and root.attributes["prismeval.cache_hit_rate"] == 0.2083
    assert root.cold_payload["output_summary"] == "done"
    assert root.cold_payload["patch_truncated"] is True
    assert len(root.cold_payload["patch_diff"].encode()) == 262144
    assert root.cold_payload["artifact_refs"]["patch"] == "trial/attempt_1/patch.diff"
    tool = next(span for span in children if span.span_type == SpanType.TOOL_CALL)
    assert tool.started_at >= calls[0].ended_at
    assert tool.status == SpanStatus.ERROR and tool.cold_payload["output"] == "private output"
    refs = {
        span.attributes.get("prismeval.subagent_ref")
        for span in children
        if span.span_type == SpanType.SUBAGENT
    }
    assert refs == {"embedded", "relative.json", "legacy.json", None}
    assert any(span.span_type == SpanType.COMPACT_EVENT for span in children)
    verifier = next(span for span in children if span.span_type == SpanType.VERIFIER)
    assert verifier.status == SpanStatus.OK and verifier.cold_payload["stdout"] == "private log"
    assert [span.attributes["prismeval.seq"] for span in spans] == list(range(len(spans)))
    assert all(
        root.started_at <= span.started_at <= span.ended_at <= root.ended_at for span in children
    )


def test_events_accept_both_formats_and_unfinished_tools() -> None:
    from prismeval.tracer.event_adapter import parse_events_to_spans

    spans = parse_events_to_spans(
        [
            {
                "event_type": "turn_start",
                "turn": 1,
                "payload": {"messages": [{"role": "user", "content": "prompt"}]},
            },
            {
                "event_type": "llm_response",
                "turn": 1,
                "payload": {
                    "usage": {"input_tokens": 10},
                    "tool_calls": [
                        {"id": "a", "function": {"name": "lookup", "arguments": '{"term":"x"}'}},
                        {"id": "b", "function": {"name": "lookup", "arguments": "broken"}},
                    ],
                },
            },
            {"type": "tool_result", "tool_call_id": "a", "content": "private result"},
            {"type": "turn_start", "turn": 2},
            {
                "type": "llm_response",
                "usage": {"input_tokens": 8},
                "tool_calls": [{"id": "c", "name": "lookup", "arguments": {"term": "y"}}],
            },
            {"type": "tool_result", "tool_call_id": "c", "output": "other"},
            {"type": "compact_event", "tokens_before": 10},
            {"type": "subagent", "name": "delegate", "usage": {"input_tokens": 2}},
            {"type": "custom"},
            {"type": "final", "message": "done", "usage": {"input_tokens": 300}},
        ],
        request_for_trace(),
    )
    assert spans[0].input_tokens == 300
    assert spans[0].attributes["prismeval.unattributed_usage"] == {"input_tokens": 280}
    calls = [span for span in spans if span.span_type == SpanType.LLM_CALL]
    assert calls[0].cold_payload["messages"][0]["content"] == "prompt"
    assert calls[1].cold_payload["messages"] is None
    tools = {
        span.cold_payload["tool_call_id"]: span
        for span in spans
        if span.span_type == SpanType.TOOL_CALL
    }
    assert tools["a"].cold_payload["arguments"] == {"term": "x"}
    assert tools["a"].cold_payload["output"] == "private result"
    assert tools["b"].cold_payload["arguments"] == "broken"
    assert tools["b"].status == SpanStatus.UNSET
    assert tools["c"].cold_payload["arguments"] == {"term": "y"}
    assert spans[0].cold_payload["output_summary"] == "done"


def test_atif_uses_cache_metrics_extra_and_keeps_final_timestamp() -> None:
    from prismeval.tracer.atif_adapter import parse_atif_to_spans

    root, _, call = parse_atif_to_spans(
        {
            "agent": {"model_name": "session-model"},
            "steps": [
                {
                    "source": "agent",
                    "timestamp": "2026-01-01T08:00:00+08:00",
                    "metrics": {"prompt_tokens": 100, "extra": {"cache_creation_input_tokens": 50}},
                },
                {
                    "source": "agent",
                    "llm_call_count": 0,
                    "message": "finished",
                    "timestamp": "2026-01-01T00:00:03Z",
                },
            ],
        },
        request_for_trace(),
    )
    assert call.model == "session-model"
    assert root.cache_write_tokens == call.cache_write_tokens == 50
    assert root.latency_ms == 3000
    assert root.ended_at == datetime(2026, 1, 1, 0, 0, 3, tzinfo=UTC)


def test_events_preserve_non_json_arguments_and_repeated_call_ids() -> None:
    from prismeval.tracer.event_adapter import parse_events_to_spans

    calls = [
        {"id": "repeated", "function": {"name": "lookup", "arguments": argument}}
        for argument in ("NaN", '{"valid": true}', r'{"x":"\ud800"}')
    ]
    spans = parse_events_to_spans(
        [
            {"type": "llm_response", "tool_calls": calls},
            {"type": "tool_result", "tool_call_id": "repeated", "content": "first"},
        ],
        request_for_trace(),
    )
    tools = [span for span in spans if span.span_type == SpanType.TOOL_CALL]
    assert len(tools) == 3
    assert tools[0].cold_payload["arguments"] == "NaN"
    assert tools[0].cold_payload["output"] == "first"
    assert tools[1].cold_payload["arguments"] == {"valid": True}
    assert tools[1].status == SpanStatus.UNSET
    assert tools[2].cold_payload["arguments"] == r'{"x":"\ud800"}'


@pytest.mark.parametrize("name", ["atif.json", "events.jsonl", "verifier.json", "execution.json"])
async def test_corrupt_artifact_raises_trace_parse_error(name: str, tmp_path: Path) -> None:
    from prismeval.errors import TraceParseError
    from prismeval.tracer.ingestor import DefaultTraceIngestor

    store = LocalArtifactStore(tmp_path)
    await store.put_bytes(f"trial/attempt_1/{name}", b"{broken\n")
    ingestor = DefaultTraceIngestor(None, store)
    with pytest.raises(TraceParseError, match=name):
        await ingestor.ingest(request_for_trace())


def test_fallback_with_execution_and_verifier_or_no_artifacts() -> None:
    from prismeval.tracer.schema import build_fallback_spans

    request = request_for_trace()
    (root,) = build_fallback_spans(request)
    assert root.span_type == SpanType.TRIAL and root.started_at == request.started_at
    assert root.attributes["prismeval.source"] == "fallback"
    root, verifier = build_fallback_spans(
        request,
        execution={"input_tokens": 100, "cache_read_tokens": 50, "output_summary": "result"},
        verifier={"reward_valid": False, "stderr": "private"},
    )
    assert root.input_tokens == 100 and root.attributes["prismeval.cache_hit_rate"] == 0.5
    assert root.cold_payload["output_summary"] == "result"
    assert verifier.status == SpanStatus.ERROR and verifier.parent_span_id == root.span_id


def test_atif_step_latency_precedence_and_zero() -> None:
    from prismeval.tracer.atif_adapter import parse_atif_to_spans

    steps = [
        {"source": "agent", "latency_ms": 0, "extra": {"latency_ms": 22}},
        {
            "source": "agent",
            "extra": {"latency_ms": 23},
            "metrics": {"extra": {"cache_write_tokens": 5}},
        },
        {"source": "agent", "extra": {}},
    ]
    spans = parse_atif_to_spans(
        {"steps": steps}, request_for_trace(), event_latencies={1: 31, 2: 32, 3: 33}
    )
    calls = [span for span in spans if span.span_type == SpanType.LLM_CALL]
    assert [(s.latency_ms, s.cache_write_tokens) for s in calls] == [(0, 0), (23, 5), (33, 0)]


@pytest.mark.parametrize("source", ["events", "atif", "atif_final_step"])
def test_adapter_tool_signals_and_cost(source: str) -> None:
    from prismeval.tracer.atif_adapter import parse_atif_to_spans
    from prismeval.tracer.event_adapter import parse_events_to_spans

    signals = {
        "blocked_by_security": True,
        "security_layer": "blacklist",
        "error_kind": "tool_arg_error",
    }
    finish = {"finish_reason": "max_iterations"}
    usage = {"input_tokens": 1000, "output_tokens": 100, "cache_write_tokens": 200}
    model = "claude-sonnet-4-6"
    if source == "events":
        spans = parse_events_to_spans(
            [
                {
                    "type": "llm_response",
                    "model": model,
                    "usage": usage,
                    "tool_calls": [{"id": "a", "name": "Bash", "arguments": {}}],
                },
                {"type": "tool_result", "tool_call_id": "a", **signals},
                {"type": "final", "metadata": {"status": "done"}, **finish},
            ],
            request_for_trace(),
        )
    else:
        spans = parse_atif_to_spans(
            {
                "extra": finish if source == "atif" else {},
                "steps": [
                    {
                        "source": "agent",
                        "model_name": model,
                        "metrics": usage,
                        "tool_calls": [{"tool_call_id": "a", "function_name": "Bash"}],
                        "observation": {"results": [{"source_call_id": "a", "extra": signals}]},
                    },
                    {
                        "source": "agent",
                        "llm_call_count": 0,
                        "extra": finish if source == "atif_final_step" else {},
                    },
                ],
            },
            request_for_trace(),
        )
    root, _, llm, tool = spans
    assert root.cold_payload["metadata"]["finish_reason"] == "max_iterations"
    for key, value in signals.items():
        assert tool.cold_payload[key] == value == tool.attributes[f"prismeval.{key}"]
    for span in (root, llm):
        assert span.attributes["prismeval.cost_source"] == "estimated"
        assert span.cost_usd == Decimal("0.004650")


@pytest.mark.parametrize("reported", [0, 0.02])
def test_reported_cost_and_mixed_root(reported: float) -> None:
    from prismeval.tracer.event_adapter import parse_events_to_spans

    event = {
        "type": "llm_response",
        "model": "gpt-4o",
        "usage": {"cost_usd": reported, "input_tokens": 1000},
    }
    root, _, llm = parse_events_to_spans([event], request_for_trace())
    for span in (root, llm):
        assert span.cost_usd == Decimal(str(reported))
        assert span.attributes["prismeval.cost_source"] == "reported"
    unknown = {"type": "llm_response", "model": "unpriced", "usage": {"input_tokens": 10}}
    spans = parse_events_to_spans([event, unknown], request_for_trace())
    assert spans[0].attributes["prismeval.cost_source"] == "unknown"
    assert spans[-1].attributes["prismeval.cost_source"] == "unknown"
    estimate = {**event, "usage": {"input_tokens": 1000, "cost_usd": None}}
    spans = parse_events_to_spans([event, unknown, estimate], request_for_trace())
    assert spans[0].attributes["prismeval.cost_source"] == "estimated"
    assert spans[0].cost_usd == Decimal(str(reported)) + Decimal("0.0025")


def test_atif_one_result_cannot_finish_two_calls_with_same_id() -> None:
    from prismeval.tracer.atif_adapter import parse_atif_to_spans

    call = {"tool_call_id": "duplicate", "function_name": "lookup", "arguments": {}}
    step = {
        "source": "agent",
        "tool_calls": [call, call],
        "observation": {"results": [{"source_call_id": "duplicate", "content": ""}]},
    }
    spans = parse_atif_to_spans({"steps": [step]}, request_for_trace(), execution={"exit_code": 1})
    tools = [span for span in spans if span.span_type == SpanType.TOOL_CALL]
    assert [span.status for span in tools] == [SpanStatus.OK, SpanStatus.ERROR]
