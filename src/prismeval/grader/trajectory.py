from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field

from prismeval.db.enums import GradeDimension, SpanStatus, SpanType
from prismeval.tracer.schema import object_fields

from .base import FailureTag, GradeItem
from .context import GradeContext

_ARG_ERROR = re.compile(
    r"invalid argument|invalid parameters?|missing required|jsondecodeerror|validation error"
    r"|unexpected keyword|unexpected parameter|tool arguments must be a valid json object"
    r"|must be of type|must be one of|must be at least|must be at most|expected an object",
    re.IGNORECASE,
)
_SHELL_ARG_ERROR = re.compile(
    r"^\s*(?:invalid parameters?\s+for\b|tool arguments must be a valid json object\b)",
    re.IGNORECASE,
)
_SHELL_TOOLS = {"Bash", "bash", "shell", "terminal", "run_command"}
_ACTIVITY_TYPES = {SpanType.TOOL_CALL, SpanType.SUBAGENT, SpanType.COMPACT_EVENT}
_MUTATING_TOOLS = {"WriteFile", "EditFile", "write_file", "edit_file", "apply_patch"}
_READ_ONLY_TOOLS = {
    "ReadFile",
    "Glob",
    "Grep",
    "read_file",
    "glob",
    "grep",
    "list_dir",
    "ToolSearch",
    "LoadSkill",
}


@dataclass(frozen=True, slots=True)
class _ToolRecord:
    turn_id: str | None
    name: str
    arguments: dict[str, Any]
    is_error: bool


def _stalled_streak(
    context: GradeContext, tool_records: list[_ToolRecord], threshold: int
) -> tuple[int, list[str]]:
    by_turn: dict[str | None, list[_ToolRecord]] = defaultdict(list)
    for record in tool_records:
        by_turn[record.turn_id].append(record)

    seen_reads: set[tuple[str, str]] = set()
    streak: list[str] = []
    evidence: list[str] = []
    longest = 0
    for turn in context.spans_by_type(SpanType.TURN)[:-1]:
        calls = by_turn.get(turn.span_id, [])
        progress = False
        for call in calls:
            if call.is_error:
                continue
            if call.name in _MUTATING_TOOLS or call.name not in _READ_ONLY_TOOLS:
                progress = True
                continue
            target = {
                key: call.arguments[key]
                for key in ("path", "pattern", "query")
                if key in call.arguments
            }
            key = (call.name, json.dumps(target or call.arguments, sort_keys=True))
            if key not in seen_reads:
                progress = True
                seen_reads.add(key)
        # Tool-free turns are handled independently by _idle_streak.
        if not calls or progress:
            streak.clear()
        else:
            streak.append(turn.span_id)
            longest = max(longest, len(streak))
            if len(streak) == threshold:
                evidence.extend(streak)
    return longest, evidence


class _TrajectoryConfig(BaseModel):
    max_repeat_tool_calls: int = Field(default=3, ge=2)
    max_tool_arg_errors: int = Field(default=0, ge=0)
    max_tool_error_rate: float = Field(default=0.5, ge=0, le=1)
    min_tool_calls_for_error_rate: int = Field(default=2, ge=1)
    max_stalled_turns: int | None = Field(default=None, ge=2)
    count_security_blocks_as_tool_errors: bool = False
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
        records: list[_ToolRecord] = []
        security_blocked_count = 0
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
            blocked = (
                span.attributes.get("prismeval.blocked_by_security") is True
                or payload.get("blocked_by_security") is True
            )
            if blocked:
                security_blocked_count += 1
            if is_error and (not blocked or config.count_security_blocks_as_tool_errors):
                errors.append(span.span_id)
            if config.max_stalled_turns is not None:
                records.append(
                    _ToolRecord(
                        span.parent_span_id,
                        span.tool_name or "",
                        object_fields(args),
                        is_error or blocked,
                    )
                )
            error_kind = span.attributes.get("prismeval.error_kind") or payload.get("error_kind")
            output_pattern = _SHELL_ARG_ERROR if span.tool_name in _SHELL_TOOLS else _ARG_ERROR
            if (
                error_kind == "tool_arg_error"
                or isinstance(args, str)
                or (isinstance(args, dict) and "_raw" in args)
                or (is_error and output_pattern.search(str(payload.get("output", ""))))
            ):
                arg_errors.append(span.span_id)

        turns = context.spans_by_type(SpanType.TURN)
        turn_count = max(len(turns), context.trace.summary.turn_count, context.turn_count)
        metadata = object_fields((await context.get_execution_artifact() or {}).get("metadata"))
        root = context.root_span()
        root_payload = object_fields(await context.get_span_payload(root.span_id)) if root else {}
        root_meta = object_fields(root_payload.get("metadata"))
        turn_limit_hit = (
            metadata.get("finish_reason") == "max_iterations"
            or root_meta.get("finish_reason") == "max_iterations"
            or (config.max_turns is not None and turn_count > config.max_turns)
            or metadata.get("max_turns_exceeded") is True
            or metadata.get("max_turns_reached") is True
        )
        max_idle, idle = _idle_streak(context, config.max_idle_turns)
        max_stalled, stalled = (
            _stalled_streak(context, records, config.max_stalled_turns)
            if config.max_stalled_turns is not None
            else (0, [])
        )
        idle.extend(stalled)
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
                "max_consecutive_stalled_turns": max_stalled,
                "security_blocked_count": security_blocked_count,
                "violations": violations,
                "evidence_span_ids": list(dict.fromkeys(evidence))[:20],
                "missing_required_tools_count": len(missing),
            },
        )
