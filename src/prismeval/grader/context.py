from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID

from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from prismeval.db.enums import GradeDimension, RunnerType, SpanType, TrialStatus
from prismeval.errors import ArtifactNotFoundError, GradingError, StorageError, ValidationError
from prismeval.storage.base import ArtifactStore
from prismeval.tracer.schema import (
    TraceSpanNode,
    TraceTree,
    attempt_prefix,
    object_fields,
)

from .base import GradeItem


class BaseGrader(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def dimension(self) -> GradeDimension: ...

    async def evaluate(self, context: GradeContext) -> GradeItem | None: ...


@dataclass(kw_only=True)
class GradeContext:
    trial_id: UUID
    run_id: UUID
    case_id: UUID
    attempt: int
    artifact_prefix: str
    trace: TraceTree
    artifact_store: ArtifactStore
    runner_type: RunnerType = RunnerType.MOCK
    trial_status: TrialStatus = TrialStatus.SUCCEEDED
    exit_code: int | None = None
    duration_ms: int | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: Decimal = Decimal("0")
    turn_count: int = 0
    error_type: str | None = None
    error_message: str | None = None
    case_title: str = ""
    case_prompt: str = field(default="", repr=False)
    case_input_payload: dict[str, Any] = field(default_factory=dict, repr=False)
    case_tags: list[str] = field(default_factory=list)
    case_grader_config: dict[str, Any] = field(default_factory=dict, repr=False)
    grader_config: dict[str, Any] = field(default_factory=dict, repr=False)
    _span_index: dict[str, TraceSpanNode] | None = field(default=None, init=False, repr=False)
    _payloads: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    _artifacts: dict[str, Any] = field(default_factory=dict, init=False, repr=False)

    def config[T: BaseModel](self, name: str, schema: type[T]) -> T:
        try:
            return schema.model_validate(self.grader_config.get(name, {}))
        except PydanticValidationError as exc:
            # Validation inputs can contain credentials and canaries.
            locations = ", ".join(
                ".".join(str(part) for part in error["loc"]) or "configuration"
                for error in exc.errors(include_input=False)
            )
            raise ValidationError(f"Invalid grader_config.{name}: {locations}") from None

    def spans_by_type(self, span_type: SpanType) -> list[TraceSpanNode]:
        return [span for span in self.trace.spans if span.span_type == span_type]

    def root_span(self) -> TraceSpanNode | None:
        return next((span for span in self.trace.spans if span.span_type == SpanType.TRIAL), None)

    def verifier_span(self) -> TraceSpanNode | None:
        return next(
            (span for span in self.trace.spans if span.span_type == SpanType.VERIFIER), None
        )

    async def get_span_payload(self, span_id: str) -> Any:
        if self._span_index is None:
            self._span_index = {span.span_id: span for span in self.trace.spans}
        if span_id not in self._payloads:
            self._payloads[span_id] = await self._read_span(self._span_index.get(span_id))
        return self._payloads[span_id]

    async def _read_span(self, span: TraceSpanNode | None) -> Any:
        if span is None or span.payload_ref is None:
            return None
        try:
            record = await self.artifact_store.read_jsonl_line(span.payload_ref)
        except ArtifactNotFoundError:
            return None
        except StorageError:
            raise GradingError(f"Cannot read grading payload for Span {span.span_id}") from None
        if (
            record.get("schema_version") == 1
            and record.get("span_id", span.span_id) != span.span_id
        ):
            return None
        return record.get("data", record)

    async def _get_artifact(self, name: str) -> Any:
        if name not in self._artifacts:
            key = f"{attempt_prefix(self.artifact_prefix, self.attempt)}/{name}"
            try:
                if name.endswith(".json"):
                    value = await self.artifact_store.get_json(key)
                else:
                    raw = await self.artifact_store.get_bytes(key)
                    value = await asyncio.to_thread(raw.decode)
            except ArtifactNotFoundError:
                value = None
            except (StorageError, UnicodeError):
                raise GradingError(f"Cannot read grading artifact {name}") from None
            self._artifacts[name] = value
        return self._artifacts[name]

    async def get_execution_artifact(self) -> dict[str, Any] | None:
        value = await self._get_artifact("execution.json")
        return value if isinstance(value, dict) else None

    async def get_verifier(self) -> dict[str, Any] | None:
        span = self.verifier_span()
        if span is not None:
            verifier = object_fields(await self.get_span_payload(span.span_id)).copy()
            for key in ("primary_reward", "reward_valid", "rewards"):
                if f"prismeval.{key}" in span.attributes:
                    verifier[key] = span.attributes[f"prismeval.{key}"]
                elif key in span.attributes:
                    verifier[key] = span.attributes[key]
            return verifier
        verifier = await self._get_artifact("verifier.json")
        if isinstance(verifier, dict):
            return verifier
        fallback = (await self.get_execution_artifact() or {}).get("verifier")
        return fallback if isinstance(fallback, dict) else None

    async def get_output_summary(self) -> str | None:
        root = self.root_span()
        if root is not None:
            output = object_fields(await self.get_span_payload(root.span_id)).get("output_summary")
            if isinstance(output, str):
                return output
        calls = self.spans_by_type(SpanType.LLM_CALL)
        if calls:
            message = object_fields(await self.get_span_payload(calls[-1].span_id)).get("message")
            if isinstance(message, str):
                return message
        output = (await self.get_execution_artifact() or {}).get("output_summary")
        return output if isinstance(output, str) else None

    async def get_patch_diff(self) -> str | None:
        root = self.root_span()
        patch = None
        if root is not None:
            payload = object_fields(await self.get_span_payload(root.span_id))
            value = payload.get("patch_diff")
            patch = value if isinstance(value, str) else None
            if patch is not None and payload.get("patch_truncated") is not True:
                return patch
        full_patch = await self._get_artifact("patch.diff")
        return full_patch if isinstance(full_patch, str) else patch
