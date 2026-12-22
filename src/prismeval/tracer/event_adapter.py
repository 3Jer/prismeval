from __future__ import annotations

import json
from collections import defaultdict, deque
from collections.abc import Iterator, Sequence
from contextlib import suppress
from datetime import datetime
from typing import Any

from prismeval.errors import TraceParseError

from .schema import (
    SpanBuilder,
    SpanRecord,
    TraceIngestRequest,
    count,
    decode_json,
    integer,
    object_fields,
    objects,
    usage_fields,
)


def _events(
    records: Sequence[dict[str, Any]],
) -> Iterator[tuple[str, int, Any, dict[str, Any]]]:
    current_turn = 1
    for record in records:
        if not isinstance(record, dict):
            raise TraceParseError("Invalid record in events.jsonl")
        kind, payload = record.get("event_type"), record.get("payload")
        if not isinstance(kind, str) or not isinstance(payload, dict):
            kind, payload = record.get("type"), record
        if not isinstance(kind, str):
            continue
        turn = integer(record.get("turn"))
        if turn is not None and turn >= 0:
            current_turn = turn
        yield kind, current_turn, record.get("timestamp"), payload


def event_latencies(records: Sequence[dict[str, Any]]) -> dict[int, int]:
    latencies: dict[int, int] = {}
    for kind, turn, _, payload in _events(records):
        if kind == "llm_response" and integer(payload.get("latency_ms")) is not None:
            latencies.setdefault(turn, count(payload["latency_ms"]))
    return latencies


def _normalize_call(call: dict[str, Any]) -> dict[str, Any]:
    function = object_fields(call.get("function")) or call
    arguments = function.get("arguments")
    if isinstance(arguments, str):
        with suppress(ValueError, RecursionError):
            decoded = decode_json(arguments)
            # Lone surrogates cannot be serialized by the UTF-8 payload API.
            json.dumps(decoded, ensure_ascii=False).encode()
            arguments = decoded
    return {
        "id": call.get("id", call.get("tool_call_id")),
        "name": function.get("name"),
        "arguments": arguments,
    }


def parse_events_to_spans(
    events: Sequence[dict[str, Any]],
    context: TraceIngestRequest,
    verifier: dict[str, Any] | None = None,
    patch_diff: str | None = None,
    *,
    execution: dict[str, Any] | None = None,
) -> list[SpanRecord]:
    records = list(_events(events))
    builder = SpanBuilder(
        context,
        "events",
        (at for _, _, at, _ in records),
        execution=execution,
        verifier=verifier,
        patch_diff=patch_diff,
    )
    messages: dict[int, Any] = {}
    pending: defaultdict[tuple[int, str | None], deque[tuple[dict[str, Any], datetime]]] = (
        defaultdict(deque)
    )
    final_usage: dict[str, Any] = {}

    for kind, turn, at, payload in records:
        if kind == "turn_start":
            builder.turn(turn, at=at)
            if "messages" in payload:
                messages[turn] = payload["messages"]
        elif kind == "llm_response":
            builder.turn(turn, at=at)
            calls = [_normalize_call(call) for call in objects(payload.get("tool_calls"))]
            builder.llm(
                turn,
                model=payload.get("model"),
                usage=usage_fields(object_fields(payload.get("usage"))),
                message=payload.get("message", payload.get("content")),
                reasoning=payload.get("reasoning"),
                tool_calls=calls,
                messages=messages.pop(turn, payload.get("messages")),
                at=at,
                latency=payload.get("latency_ms"),
                finishes_at_timestamp=True,
            )
            for call in calls:
                call_id = call["id"]
                key = call_id if isinstance(call_id, str) else None
                pending[turn, key].append((call, builder.cursor))
        elif kind == "tool_result":
            builder.turn(turn, at=at)
            call_id = payload.get("tool_call_id")
            matches = pending.get((turn, call_id)) if isinstance(call_id, str) else None
            call, _ = matches.popleft() if matches else ({}, None)
            builder.tool(
                turn,
                call_id=call_id,
                name=payload.get("tool_name") or call.get("name"),
                arguments=call.get("arguments", payload.get("arguments")),
                output=payload.get("output", payload.get("content")),
                is_error=payload.get("is_error") is True,
                blocked_by_security=payload.get("blocked_by_security") is True,
                security_layer=payload.get("security_layer"),
                error_kind=payload.get("error_kind"),
                at=at,
                latency=payload.get("latency_ms"),
                finishes_at_timestamp=True,
            )
        elif kind == "final":
            summary = payload.get("output_summary", payload.get("message"))
            if summary is not None:
                builder.root_payload["output_summary"] = summary
            final_usage = object_fields(payload.get("usage"))
            metadata = object_fields(payload.get("metadata"))
            if not metadata and "event_type" not in payload and "type" not in payload:
                metadata = {
                    key: value
                    for key, value in payload.items()
                    if key not in {"output_summary", "message", "usage"}
                }
            reason = payload.get("finish_reason")
            if isinstance(reason, str) and reason:
                metadata = {**metadata, "finish_reason": reason}
            if metadata:
                builder.root_payload["metadata"] = metadata
            builder.record_final_time(at)
        elif kind in ("compact_event", "subagent"):
            builder.extension(kind, payload, turn, at)

    for (turn, _), calls in pending.items():
        for call, at in calls:
            builder.tool(
                turn,
                call_id=call["id"],
                name=call["name"],
                arguments=call["arguments"],
                output=None,
                at=at,
                unfinished=True,
            )
    return builder.finish(final_usage)
