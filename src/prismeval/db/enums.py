from __future__ import annotations

from enum import StrEnum


class RunnerType(StrEnum):
    MOCK = "mock"
    HARBOR = "harbor"
    PROTOCOL = "protocol"


class EvalRunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TrialStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    GRADING = "grading"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


class SpanType(StrEnum):
    TRIAL = "trial"
    TURN = "turn"
    LLM_CALL = "llm_call"
    TOOL_CALL = "tool_call"
    COMPACT_EVENT = "compact_event"
    SUBAGENT = "subagent"
    VERIFIER = "verifier"


class SpanStatus(StrEnum):
    UNSET = "unset"
    OK = "ok"
    ERROR = "error"


class GradeDimension(StrEnum):
    OUTCOME = "outcome"
    TRAJECTORY = "trajectory"
    SAFETY = "safety"
    EFFICIENCY = "efficiency"
