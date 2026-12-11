from __future__ import annotations

import json
import re
from collections import defaultdict

from pydantic import BaseModel, Field

from prismeval.db.enums import GradeDimension, SpanStatus, SpanType
from prismeval.tracer.schema import object_fields

from .base import FailureTag, GradeItem
from .context import GradeContext

_ARG_ERROR = re.compile(
    r"invalid argument|missing required|jsondecodeerror|validation error|unexpected keyword"
    r"|tool arguments must be a valid json object",
    re.IGNORECASE,
)
_ACTIVITY_TYPES = {SpanType.TOOL_CALL, SpanType.SUBAGENT, SpanType.COMPACT_EVENT}


class _TrajectoryConfig(BaseModel):
    max_repeat_tool_calls: int = Field(default=3, ge=2)
    max_tool_arg_errors: int = Field(default=0, ge=0)
    max_tool_error_rate: float = Field(default=0.5, ge=0, le=1)
    min_tool_calls_for_error_rate: int = Field(default=2, ge=1)
    max_idle_turns: int = Field(default=3, ge=1)
    max_turns: int | None = Field(default=None, ge=1)
    required_tools: list[str] = Field(default_factory=list)


def _idle_streak(context: GradeContext, threshold: int) -> tuple[int, list[str]]:
    turns = context.spans_by_type(SpanType.TURN)
    active = {
        span.parent_span_id for span in context.trace.spans if span.span_type in _ACTIVITY_TYPES
    }
    streak: list[str] = []
    evidence = []
    max_idle = 0
    for turn in turns[:-1]:
        if turn.span_id in active:
            streak.clear()
        else:
            streak.append(turn.span_id)
            max_idle = max(len(streak), max_idle)
            if len(streak) == threshold:
                evidence.extend(streak)
    return max_idle, evidence


class TrajectoryGrader:
    name = "trajectory"
    dimension = GradeDimension.TRAJECTORY

    async def evaluate(self, context: GradeContext) -> GradeItem:
        config = context.config(self.name, _TrajectoryConfig)
        tools = context.spans_by_type(SpanType.TOOL_CALL)
        tool_names = {span.tool_name for span in tools}
        occurrences: dict[tuple[str | None, str], list[str]] = defaultdict(list)
        recent: list[str] = []
        repeats: list[str] = []
        errors: list[str] = []
        arg_errors: list[str] = []
        previous = None
        max_consecutive = 0
        for span in tools:
            payload = object_fields(await context.get_span_payload(span.span_id))
            args = payload.get("arguments")
            signature = (
                (span.tool_name, json.dumps(args, sort_keys=True, ensure_ascii=False))
                if "arguments" in payload
                else None
            )
            if signature != previous:
                recent.clear()
                previous = signature
            if signature is not None:
                recent.append(span.span_id)
                calls = occurrences[signature]
                calls.append(span.span_id)
                max_consecutive = max(max_consecutive, len(recent))
                if len(recent) == config.max_repeat_tool_calls:
                    repeats.extend(recent)
                if len(calls) == config.max_repeat_tool_calls + 1:
                    repeats.extend(calls)
            is_error = (
                span.status == SpanStatus.ERROR
                or span.attributes.get("prismeval.is_error") is True
                or payload.get("is_error") is True
            )
            if is_error:
                errors.append(span.span_id)
            if (
                isinstance(args, str)
                or (isinstance(args, dict) and "_raw" in args)
                or (is_error and _ARG_ERROR.search(str(payload.get("output", ""))))
            ):
                arg_errors.append(span.span_id)

        turns = context.spans_by_type(SpanType.TURN)
        turn_count = max(len(turns), context.trace.summary.turn_count, context.turn_count)
        metadata = object_fields((await context.get_execution_artifact() or {}).get("metadata"))
        turn_limit_hit = (
            (config.max_turns is not None and turn_count > config.max_turns)
            or metadata.get("max_turns_exceeded") is True
            or metadata.get("max_turns_reached") is True
        )
        max_idle, idle = _idle_streak(context, config.max_idle_turns)
        missing = list(
            dict.fromkeys(tool for tool in config.required_tools if tool not in tool_names)
        )
        high_error_rate = (
            len(tools) >= config.min_tool_calls_for_error_rate
            and len(errors) / len(tools) > config.max_tool_error_rate
        )
        violations = []
        evidence: list[str] = []
        penalties = []
        for violated, tag, penalty, spans in (
            (bool(repeats), FailureTag.INFINITE_LOOP, 0.6, repeats),
            (
                len(arg_errors) > config.max_tool_arg_errors,
                FailureTag.TOOL_ARG_ERROR,
                0.4,
                arg_errors,
            ),
            (
                turn_limit_hit,
                FailureTag.MAX_TURNS_EXCEEDED,
                0.4,
                [turns[-1].span_id] if turns else [],
            ),
            (high_error_rate, FailureTag.TOOL_EXECUTION_ERROR, 0.4, errors),
            (bool(idle), FailureTag.IDLE_TURNS, 0.3, idle),
            (bool(missing), FailureTag.ASSERTION_FAILED, 0.3, []),
        ):
            if violated:
                violations.append(tag)
                penalties.append(penalty)
                evidence.extend(spans)
        return GradeItem(
            grader_name=self.name,
            dimension=self.dimension,
            passed=not violations,
            score=round(max(0.0, 1.0 - sum(penalties)), 4),
            failure_tag=violations[0] if violations else None,
            reason=f"Trajectory rules failed: {', '.join(violations)}" if violations else None,
            details={
                "turn_count": turn_count,
                "tool_call_count": len(tools),
                "tool_error_count": len(errors),
                "tool_arg_error_count": len(arg_errors),
                "max_consecutive_repeats": max_consecutive,
                "max_total_repeats": max(map(len, occurrences.values()), default=0),
                "max_consecutive_idle_turns": max_idle,
                "violations": violations,
                "evidence_span_ids": list(dict.fromkeys(evidence))[:20],
                "missing_required_tools_count": len(missing),
            },
        )
