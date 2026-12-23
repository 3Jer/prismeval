from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from math import isfinite
from typing import Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    computed_field,
    field_validator,
    model_validator,
)

from prismeval.db.enums import RunnerType, SpanStatus, SpanType, TrialStatus

from .pricing import estimate_cost_usd, normalize_cost

type TraceSource = Literal["atif", "events", "fallback"]
type TraceView = Literal["tree", "flat"]

BILLABLE_SPAN_TYPES = (SpanType.LLM_CALL, SpanType.SUBAGENT, SpanType.COMPACT_EVENT)

OPERATIONS = {
    SpanType.TRIAL: "trial",
    SpanType.TURN: "turn",
    SpanType.LLM_CALL: "chat",
    SpanType.TOOL_CALL: "execute_tool",
    SpanType.COMPACT_EVENT: "compact_context",
    SpanType.SUBAGENT: "invoke_agent",
    SpanType.VERIFIER: "verify",
}
_MAX_INTEGER = 2**31 - 1
PATCH_LIMIT = 262144


def attempt_prefix(artifact_prefix: str, attempt: int) -> str:
    return f"{artifact_prefix}/attempt_{attempt}"


def decode_json(value: str | bytes) -> Any:
    def finite_float(number: str) -> float:
        result = float(number)
        if not isfinite(result):
            raise ValueError("Non-finite JSON number")
        return result

    return json.loads(value, parse_float=finite_float, parse_constant=finite_float)


def make_trace_id(trial_id: UUID) -> str:
    return trial_id.hex


def make_span_id(trial_id: UUID, attempt: int, seq: int, logical_key: str) -> str:
    return sha256(f"{trial_id.hex}:{attempt}:{seq}:{logical_key}".encode()).hexdigest()[:16]


def compute_cache_hit_rate(input_tokens: int, cache_read_tokens: int) -> float | None:
    if input_tokens <= 0:
        return None
    return round(min(1.0, max(0.0, cache_read_tokens / input_tokens)), 4)


def integer(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def count(value: Any) -> int:
    return min(_MAX_INTEGER, max(0, integer(value) or 0))


def timestamp(value: Any) -> datetime | None:
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if isinstance(value, datetime):
            return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    except (ValueError, OverflowError):
        return None
    return None


def object_fields(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def objects(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def short_text(value: Any, limit: int = 128) -> str | None:
    return value.replace("\0", "")[:limit] if isinstance(value, str) else None


def elapsed_ms(started_at: datetime, ended_at: datetime) -> int:
    return count(round((ended_at - started_at) / timedelta(milliseconds=1)))


class _Usage(BaseModel):
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cache_read_tokens: int = Field(default=0, ge=0)
    cache_write_tokens: int = Field(default=0, ge=0)
    cost_usd: Decimal = Field(default=Decimal("0.000000"), ge=0)

    @field_validator("cost_usd", mode="before")
    @classmethod
    def _cost(cls, value: Any) -> Decimal:
        return normalize_cost(value)


class _SpanFields(_Usage):
    model_config = ConfigDict(from_attributes=True)

    trace_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    span_id: str = Field(pattern=r"^[0-9a-f]{16}$")
    parent_span_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{16}$")
    span_type: SpanType
    name: str = Field(min_length=1, max_length=256)
    status: SpanStatus = SpanStatus.OK
    model: str | None = Field(default=None, max_length=128)
    tool_name: str | None = Field(default=None, max_length=128)
    started_at: datetime
    ended_at: datetime | None = None
    latency_ms: int | None = Field(default=None, ge=0)
    attributes: dict[str, Any] = Field(default_factory=dict)

    @field_validator("name", "model", "tool_name", mode="before")
    @classmethod
    def _truncate(cls, value: Any, info: ValidationInfo) -> str | None:
        return short_text(value, 256 if info.field_name == "name" else 128)

    @field_validator("started_at", "ended_at")
    @classmethod
    def _utc(cls, value: datetime | None) -> datetime | None:
        return timestamp(value)

    @model_validator(mode="after")
    def _ordered(self) -> _SpanFields:
        if self.ended_at is not None and self.ended_at < self.started_at:
            self.ended_at = self.started_at
        return self


class SpanRecord(_SpanFields):
    cold_payload: dict[str, Any] | None = None


class TraceSummary(_Usage):
    total_spans: int = 0
    turn_count: int = 0
    llm_call_count: int = 0
    tool_call_count: int = 0
    compact_event_count: int = 0
    subagent_count: int = 0
    verifier_count: int = 0
    error_span_count: int = 0
    duration_ms: int = 0
    cache_hit_rate: float | None = None


class TraceSpanNode(_SpanFields):
    id: UUID
    trial_id: UUID
    payload_ref: str | None = None
    children: list[TraceSpanNode] = Field(default_factory=list)

    @computed_field
    @property
    def has_payload(self) -> bool:
        return self.payload_ref is not None


class TraceTree(BaseModel):
    trial_id: UUID
    trace_id: str
    view: TraceView
    summary: TraceSummary
    spans: list[TraceSpanNode]


class SpanPayloadResult(BaseModel):
    trial_id: UUID
    span_id: str
    span_type: SpanType
    payload_ref: str | None
    payload: Any


class TraceIngestRequest(BaseModel):
    trial_id: UUID
    run_id: UUID
    attempt: int = Field(ge=1)
    artifact_prefix: str
    runner_type: RunnerType
    agent_name: str = ""
    agent_version: str = ""
    prompt: str | None = None
    started_at: datetime | None = None
    duration_ms: int | None = None
    exit_code: int | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: Decimal = Decimal("0")
    turn_count: int = 0
    error_type: str | None = None
    error_message: str | None = None
    lease_owner: str | None = None
    expected_status: TrialStatus | None = None


class TraceIngestResult(BaseModel):
    trial_id: UUID
    trace_id: str
    attempt: int
    source: TraceSource
    span_count: int
    payload_count: int
    payload_key: str | None = None
    duration_ms: int | None = None
    exit_code: int | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: Decimal = Decimal("0")
    turn_count: int = 0


def usage_fields(*sources: dict[str, Any]) -> dict[str, Any]:
    aliases = {
        "input_tokens": ("input_tokens", "prompt_tokens", "total_prompt_tokens"),
        "output_tokens": ("output_tokens", "completion_tokens", "total_completion_tokens"),
        "cache_read_tokens": ("cache_read_tokens", "cached_tokens", "total_cached_tokens"),
        "cache_write_tokens": (
            "cache_write_tokens",
            "cache_creation_input_tokens",
            "total_cache_write_tokens",
        ),
        "cost_usd": ("cost_usd", "total_cost_usd"),
    }
    result = {}
    for field, keys in aliases.items():
        for source in sources:
            value = next((source[key] for key in keys if source.get(key) is not None), None)
            if value is not None:
                result[field] = normalize_cost(value) if field == "cost_usd" else count(value)
                break
    return result


def sum_usage(spans: Iterable[_SpanFields]) -> dict[str, Any]:
    totals = dict.fromkeys(_Usage.model_fields, 0)
    for span in spans:
        for field in totals:
            totals[field] += getattr(span, field)
    return usage_fields(totals)


def _reward(value: Any) -> float | int | None:
    if type(value) in (int, float):
        try:
            if isfinite(value):
                return value
        except OverflowError:
            pass
    return None


class SpanBuilder:
    def __init__(
        self,
        request: TraceIngestRequest,
        source: TraceSource,
        timestamps: Iterable[Any],
        *,
        execution: dict[str, Any] | None,
        verifier: dict[str, Any] | None,
        patch_diff: str | None,
    ) -> None:
        self.request = request
        self.execution = execution or {}
        self.verifier = verifier
        self.base = (
            next((time for value in timestamps if (time := timestamp(value)) is not None), None)
            or timestamp(request.started_at)
            or datetime.now(UTC)
        )
        self.cursor = self.base
        self.spans: list[SpanRecord] = []
        self.turns: dict[int, SpanRecord] = {}
        self.turn_calls: dict[int, list[SpanRecord]] = {}
        self.billing: list[SpanRecord] = []

        refs = {
            key: value
            for key, value in object_fields(self.execution.get("artifact_refs")).items()
            if len(key) <= 64
            and isinstance(value, str)
            and len(value) <= 512
            and value
            and value.isprintable()
        }
        patch = patch_diff.encode("utf-8") if patch_diff is not None else b""
        if patch_diff is not None:
            refs["patch"] = f"{attempt_prefix(request.artifact_prefix, request.attempt)}/patch.diff"
        error_type = request.error_type or self.execution.get("error_type")
        exit_code = integer(self.execution.get("exit_code", request.exit_code))
        self.failed = bool(error_type or (exit_code is not None and exit_code != 0))
        self.root_payload = {
            "instruction": request.prompt,
            "output_summary": self.execution.get("output_summary"),
            "error_message": request.error_message or self.execution.get("error_message"),
            "artifact_refs": refs,
            "patch_diff": patch[:PATCH_LIMIT].decode("utf-8", errors="ignore")
            if patch_diff is not None
            else None,
            "patch_truncated": len(patch) > PATCH_LIMIT,
        }
        self.root = self.add(
            SpanType.TRIAL,
            short_text(request.agent_name),
            at=self.base,
            status=SpanStatus.ERROR if self.failed else SpanStatus.OK,
            attributes={
                "prismeval.runner_type": request.runner_type.value,
                "prismeval.source": source,
                "prismeval.agent_name": short_text(request.agent_name),
                "prismeval.agent_version": short_text(request.agent_version),
                "prismeval.exit_code": exit_code,
                "prismeval.error_type": short_text(error_type),
                "prismeval.artifact_refs": refs,
            },
            payload=self.root_payload,
        )

    def add(
        self,
        kind: SpanType,
        label: str | None = None,
        *,
        parent: SpanRecord | None = None,
        at: Any = None,
        latency: Any = None,
        finishes_at_timestamp: bool = False,
        status: SpanStatus = SpanStatus.OK,
        attributes: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
        usage: dict[str, Any] | None = None,
        model: str | None = None,
        tool_name: str | None = None,
    ) -> SpanRecord:
        operation = OPERATIONS[kind]
        name = (
            f"turn.{label}"
            if kind == SpanType.TURN
            else (f"{operation} {label}" if label else operation)
        )
        seq = len(self.spans)
        latency_ms = count(latency) if integer(latency) is not None else None
        explicit = timestamp(at)
        start = explicit or self.cursor
        duration = timedelta(milliseconds=latency_ms or 0)
        end = start
        if finishes_at_timestamp and explicit is not None:
            start = max(
                datetime.min.replace(tzinfo=UTC),
                explicit - min(duration, explicit - datetime.min.replace(tzinfo=UTC)),
            )
        else:
            end = start + min(duration, datetime.max.replace(tzinfo=UTC) - start)
        self.cursor = max(self.cursor, end)
        span = SpanRecord(
            trace_id=make_trace_id(self.request.trial_id),
            span_id=make_span_id(self.request.trial_id, self.request.attempt, seq, name),
            parent_span_id=parent.span_id if parent else None,
            span_type=kind,
            name=name,
            status=status,
            model=model,
            tool_name=tool_name,
            started_at=start,
            ended_at=end,
            latency_ms=latency_ms,
            cold_payload=payload,
            attributes={
                **(attributes or {}),
                "prismeval.seq": seq,
                "prismeval.attempt": self.request.attempt,
                "gen_ai.operation.name": operation,
            },
            **(usage or {}),
        )
        self.spans.append(span)
        if kind in BILLABLE_SPAN_TYPES:
            self.billing.append(span)
        return span

    def record_final_time(self, value: Any) -> None:
        at = timestamp(value)
        if at is not None:
            self.cursor = max(self.cursor, at)
            self.root.ended_at = max(self.root.ended_at, at)

    def turn(self, turn: int, *, at: Any = None, step_id: int | None = None) -> SpanRecord:
        if turn not in self.turns:
            self.turns[turn] = self.add(
                SpanType.TURN,
                str(turn),
                parent=self.root,
                at=at,
                attributes={"prismeval.turn": turn, "prismeval.step_id": step_id},
            )
            self.turn_calls[turn] = []
        return self.turns[turn]

    def llm(
        self,
        turn: int,
        *,
        model: Any,
        usage: dict[str, Any],
        tool_calls: list[dict[str, Any]],
        message: Any = None,
        reasoning: Any = None,
        messages: Any = None,
        at: Any = None,
        latency: Any = None,
        finishes_at_timestamp: bool = False,
    ) -> None:
        model = short_text(model)
        cost_source = "reported"
        if usage.get("cost_usd") is None:
            estimate = estimate_cost_usd(
                model,
                input_tokens=usage.get("input_tokens", 0),
                output_tokens=usage.get("output_tokens", 0),
                cache_read_tokens=usage.get("cache_read_tokens", 0),
                cache_write_tokens=usage.get("cache_write_tokens", 0),
            )
            cost_source = "estimated" if estimate is not None else "unknown"
            if estimate is not None:
                usage = {**usage, "cost_usd": estimate}
        span = self.add(
            SpanType.LLM_CALL,
            model,
            parent=self.turns[turn],
            at=at,
            latency=latency,
            finishes_at_timestamp=finishes_at_timestamp,
            model=model,
            usage=usage,
            attributes={
                "prismeval.turn": turn,
                "prismeval.cost_source": cost_source,
                "gen_ai.request.model": model,
                "gen_ai.usage.input_tokens": usage.get("input_tokens", 0),
                "gen_ai.usage.output_tokens": usage.get("output_tokens", 0),
                "gen_ai.usage.cache_read.input_tokens": usage.get("cache_read_tokens", 0),
                "gen_ai.usage.cache_creation.input_tokens": usage.get("cache_write_tokens", 0),
                "prismeval.cache_hit_rate": compute_cache_hit_rate(
                    usage.get("input_tokens", 0), usage.get("cache_read_tokens", 0)
                ),
                "prismeval.tool_call_count": len(tool_calls),
                "prismeval.has_reasoning": bool(reasoning),
            },
            payload={
                "messages": messages,
                "message": message,
                "reasoning": reasoning,
                "tool_calls": tool_calls,
            },
        )
        self.turn_calls[turn].append(span)

    def tool(
        self,
        turn: int,
        *,
        call_id: Any,
        name: Any,
        arguments: Any,
        output: Any,
        is_error: bool = False,
        blocked_by_security: bool = False,
        security_layer: str | None = None,
        error_kind: str | None = None,
        unfinished: bool = False,
        at: Any = None,
        latency: Any = None,
        finishes_at_timestamp: bool = False,
    ) -> None:
        signals: dict[str, Any] = {}
        if blocked_by_security:
            signals["blocked_by_security"] = True
        if layer := short_text(security_layer):
            signals["security_layer"] = layer
        if kind := short_text(error_kind):
            signals["error_kind"] = kind
        is_error = is_error or (unfinished and self.failed)
        status = (
            SpanStatus.ERROR if is_error else (SpanStatus.UNSET if unfinished else SpanStatus.OK)
        )
        name = name if isinstance(name, str) and name else "unknown"
        self.add(
            SpanType.TOOL_CALL,
            name,
            parent=self.turns[turn],
            tool_name=short_text(name),
            at=at,
            latency=latency,
            finishes_at_timestamp=finishes_at_timestamp,
            status=status,
            attributes={
                "prismeval.turn": turn,
                "gen_ai.tool.name": short_text(name),
                "gen_ai.tool.call.id": short_text(call_id),
                "prismeval.is_error": is_error,
                **{f"prismeval.{key}": value for key, value in signals.items()},
            },
            payload={
                "tool_call_id": call_id,
                "tool_name": name,
                "arguments": arguments,
                "output": output,
                "is_error": is_error,
                **signals,
            },
        )

    def extension(self, kind: str, event: dict[str, Any], turn: int | None, at: Any) -> None:
        parent = self.turns.get(turn, self.root)
        if kind == "compact_event":
            self.add(
                SpanType.COMPACT_EVENT,
                parent=parent,
                at=at,
                latency=event.get("latency_ms"),
                attributes={
                    "prismeval.turn": turn,
                    "prismeval.tokens_before": integer(event.get("tokens_before")),
                    "prismeval.tokens_after": integer(event.get("tokens_after")),
                    "prismeval.strategy": short_text(event.get("strategy")),
                },
                payload={"summary": event.get("summary"), "event": event},
                usage=usage_fields(object_fields(event.get("usage"))),
            )
        elif kind == "subagent":
            name = short_text(
                event.get("subagent_name") or event.get("agent_name") or event.get("name")
            )
            ref = (
                event.get("subagent_ref")
                or event.get("trajectory_id")
                or event.get("trajectory_path")
            )
            self.add(
                SpanType.SUBAGENT,
                name,
                parent=parent,
                at=at,
                latency=event.get("latency_ms"),
                attributes={
                    "prismeval.turn": turn,
                    "gen_ai.agent.name": name,
                    "prismeval.subagent_ref": short_text(ref, 512),
                },
                payload={
                    "subagent_ref": ref,
                    "input": event.get("input"),
                    "output": event.get("output"),
                    "event": event,
                },
                usage=usage_fields(object_fields(event.get("usage"))),
            )

    def finish(
        self, *fallback_usage: dict[str, Any], fallback_turns: Any = None
    ) -> list[SpanRecord]:
        if self.verifier is not None:
            rewards = {
                key: number
                for key, value in object_fields(self.verifier.get("rewards")).items()
                if (number := _reward(value)) is not None
            }
            reward = _reward(self.verifier.get("primary_reward"))
            valid = self.verifier.get("reward_valid") is True
            self.root.attributes.update(
                {
                    "prismeval.primary_reward": reward,
                    "prismeval.reward_valid": valid,
                }
            )
            self.add(
                SpanType.VERIFIER,
                parent=self.root,
                status=SpanStatus.OK if valid else SpanStatus.ERROR,
                attributes={
                    "prismeval.primary_reward": reward,
                    "prismeval.reward_valid": valid,
                    "prismeval.rewards": {
                        key: value
                        for key, value in list(rewards.items())[:32]
                        if len(key) <= 128 and key.isprintable()
                    }
                    if rewards
                    else None,
                },
                payload={
                    "rewards": rewards or None,
                    "primary_reward": reward,
                    "reward_valid": valid,
                    "stdout": self.verifier.get("stdout"),
                    "stderr": self.verifier.get("stderr"),
                },
            )

        by_id = {span.span_id: span for span in self.spans}
        for span in reversed(self.spans[1:]):
            parent = by_id[span.parent_span_id]
            parent.started_at = min(parent.started_at, span.started_at)
            parent.ended_at = max(parent.ended_at, span.ended_at)
        for turn, span in self.turns.items():
            self._summarize(span, sum_usage(self.turn_calls[turn]))
        llms = [span for span in self.billing if span.span_type == SpanType.LLM_CALL]
        source = "unknown"
        if llms and all(span.attributes["prismeval.cost_source"] == "reported" for span in llms):
            source = "reported"
        elif any(
            span.attributes["prismeval.cost_source"] == "estimated" and span.cost_usd > 0
            for span in llms
        ):
            source = "estimated"
        self.root.attributes["prismeval.cost_source"] = source
        metrics = sum_usage(self.billing)
        totals = usage_fields(*fallback_usage, self.execution, self.request.model_dump())
        # Preserve the existing precedence of per-model prices over fallback costs.
        fallback_cost = totals.pop("cost_usd", None)
        if not llms and fallback_cost:
            metrics["cost_usd"] = fallback_cost
        # Session counters include calls already charged above. Keep any
        # unallocated remainder on the root, without inventing a model call.
        remainder = {}
        for field, value in totals.items():
            if value > metrics[field]:
                remainder[field] = value - metrics[field]
                metrics[field] = value
        if remainder:
            self.root.attributes["prismeval.unattributed_usage"] = remainder
        duration = count(self.execution.get("duration_ms", self.request.duration_ms))
        interval = timedelta(milliseconds=duration)
        self.root.ended_at = max(
            self.root.ended_at,
            self.base + min(interval, datetime.max.replace(tzinfo=UTC) - self.base),
        )
        self._summarize(self.root, metrics)
        self.root.attributes["prismeval.turn_count"] = len(self.turns) or count(
            fallback_turns or self.execution.get("turn_count") or self.request.turn_count
        )
        self.root.cold_payload = self.root_payload if any(self.root_payload.values()) else None
        return self.spans

    @staticmethod
    def _summarize(span: SpanRecord, usage: dict[str, Any]) -> None:
        for field, value in usage.items():
            setattr(span, field, value)
        span.latency_ms = elapsed_ms(span.started_at, span.ended_at)
        span.attributes["prismeval.cache_hit_rate"] = compute_cache_hit_rate(
            span.input_tokens, span.cache_read_tokens
        )


def build_fallback_spans(
    request: TraceIngestRequest,
    *,
    execution: dict[str, Any] | None = None,
    verifier: dict[str, Any] | None = None,
    patch_diff: str | None = None,
) -> list[SpanRecord]:
    return SpanBuilder(
        request, "fallback", (), execution=execution, verifier=verifier, patch_diff=patch_diff
    ).finish()
