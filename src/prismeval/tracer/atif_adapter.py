from __future__ import annotations

from collections import defaultdict, deque
from typing import Any

from prismeval.errors import TraceParseError
from prismeval.storage.atif import is_atif_turn

from .schema import (
    SpanBuilder,
    SpanRecord,
    TraceIngestRequest,
    integer,
    object_fields,
    objects,
    usage_fields,
)


def parse_atif_to_spans(
    atif: dict[str, Any],
    context: TraceIngestRequest,
    verifier: dict[str, Any] | None = None,
    patch_diff: str | None = None,
    event_latencies: dict[int, int] | None = None,
    *,
    execution: dict[str, Any] | None = None,
) -> list[SpanRecord]:
    steps = atif.get("steps") if isinstance(atif, dict) else None
    if (
        not isinstance(steps, list)
        or not steps
        or any(
            not isinstance(step, dict) or step.get("source") not in ("user", "system", "agent")
            for step in steps
        )
    ):
        raise TraceParseError("Invalid steps in atif.json")
    agent = object_fields(atif.get("agent"))
    context = context.model_copy(
        update={
            "agent_name": context.agent_name or agent.get("name"),
            "agent_version": context.agent_version or agent.get("version"),
        }
    )
    extensions = objects(object_fields(atif.get("extra")).get("events"))
    builder = SpanBuilder(
        context,
        "atif",
        (item.get("timestamp") for item in (*steps, *extensions)),
        execution=execution,
        verifier=verifier,
        patch_diff=patch_diff,
    )
    first_user = next((step.get("message") for step in steps if step["source"] == "user"), None)
    if first_user is not None:
        builder.root_payload["instruction"] = first_user

    reason = object_fields(atif.get("extra")).get("finish_reason") or object_fields(
        steps[-1].get("extra")
    ).get("finish_reason")
    if isinstance(reason, str) and reason:
        builder.root_payload["metadata"] = {"finish_reason": reason}

    turn = 0
    for step in steps:
        if step["source"] != "agent":
            continue
        if not is_atif_turn(step):
            if step.get("message") is not None:
                builder.root_payload["output_summary"] = step["message"]
            builder.record_final_time(step.get("timestamp"))
            continue
        tool_calls = objects(step.get("tool_calls"))
        results = objects(object_fields(step.get("observation")).get("results"))
        turn += 1
        at = step.get("timestamp")
        builder.turn(turn, at=at, step_id=integer(step.get("step_id")))
        if step.get("llm_call_count") != 0:
            metrics = object_fields(step.get("metrics"))
            latency = step.get("latency_ms")
            if latency is None:
                latency = object_fields(step.get("extra")).get("latency_ms")
            if latency is None:
                latency = (event_latencies or {}).get(turn)
            builder.llm(
                turn,
                model=step.get("model_name") or agent.get("model_name"),
                usage=usage_fields(metrics, object_fields(metrics.get("extra"))),
                tool_calls=tool_calls,
                message=step.get("message"),
                reasoning=step.get("reasoning_content"),
                at=at,
                latency=latency,
            )
        by_call: defaultdict[str, deque[dict[str, Any]]] = defaultdict(deque)
        for result in results:
            if isinstance(source_id := result.get("source_call_id"), str):
                by_call[source_id].append(result)
        for call in tool_calls:
            call_id = call.get("tool_call_id")
            matches = by_call.get(call_id) if isinstance(call_id, str) else None
            unfinished = not matches
            result = matches.popleft() if matches else {}
            extra = object_fields(result.get("extra"))
            builder.tool(
                turn,
                call_id=call_id,
                name=call.get("function_name"),
                arguments=call.get("arguments"),
                output=result.get("content"),
                unfinished=unfinished,
                is_error=extra.get("is_error") is True,
                blocked_by_security=extra.get("blocked_by_security") is True,
                security_layer=extra.get("security_layer"),
                error_kind=extra.get("error_kind"),
                latency=extra.get("latency_ms"),
            )
        for result in results:
            refs = result.get("subagent_trajectory_ref")
            for ref in refs if isinstance(refs, list) else [refs]:
                if isinstance(ref, str) and ref:
                    builder.extension("subagent", {"subagent_ref": ref}, turn, None)
                elif isinstance(ref, dict):
                    builder.extension(
                        "subagent", {**object_fields(ref.get("extra")), **ref}, turn, None
                    )

    for event in extensions:
        builder.extension(
            event.get("type"), event, integer(event.get("turn")), event.get("timestamp")
        )

    final_metrics = object_fields(atif.get("final_metrics"))
    return builder.finish(final_metrics, object_fields(final_metrics.get("extra")))
