from __future__ import annotations

import asyncio
import logging
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prismeval.db.enums import SpanType
from prismeval.db.models import Trial
from prismeval.errors import ArtifactNotFoundError, StorageError, TraceParseError
from prismeval.storage.base import ArtifactStore

from .atif_adapter import parse_atif_to_spans
from .event_adapter import event_latencies, parse_events_to_spans
from .schema import (
    TraceIngestRequest,
    TraceIngestResult,
    TraceSource,
    attempt_prefix,
    build_fallback_spans,
    decode_json,
    make_trace_id,
)
from .writer import TraceWriter

logger = logging.getLogger(__name__)


def _decode_object(raw: bytes, artifact: str) -> dict[str, Any]:
    try:
        obj = decode_json(raw)
        if not isinstance(obj, dict):
            raise ValueError("Expected a JSON object")
    except (ValueError, RecursionError) as exc:
        raise TraceParseError(f"Invalid JSON object in {artifact}") from exc
    return obj


def _decode_events(raw: bytes) -> list[dict[str, Any]]:
    return [
        _decode_object(line, f"events.jsonl line {number}")
        for number, line in enumerate(raw.splitlines(), 1)
    ]


class TraceIngestor(Protocol):
    async def ingest(self, request: TraceIngestRequest) -> TraceIngestResult: ...


class NoopTraceIngestor:
    async def ingest(self, request: TraceIngestRequest) -> TraceIngestResult:
        return TraceIngestResult(
            trial_id=request.trial_id,
            trace_id=make_trace_id(request.trial_id),
            attempt=request.attempt,
            source="fallback",
            span_count=0,
            payload_count=0,
        )


class DefaultTraceIngestor:
    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], artifact_store: ArtifactStore
    ) -> None:
        self._session_factory = session_factory
        self._artifact_store = artifact_store
        self._writer = TraceWriter(session_factory, artifact_store)

    async def ingest(self, request: TraceIngestRequest) -> TraceIngestResult:
        prefix = attempt_prefix(request.artifact_prefix, request.attempt)
        raw_execution, raw_verifier, raw_patch = await asyncio.gather(
            self._read(f"{prefix}/execution.json"),
            self._read(f"{prefix}/verifier.json"),
            self._read(f"{prefix}/patch.diff"),
        )
        execution = await self._decode_optional(raw_execution, "execution.json")
        verifier = await self._decode_optional(raw_verifier, "verifier.json")
        if (
            verifier is None
            and execution is not None
            and isinstance(execution.get("verifier"), dict)
        ):
            verifier = execution["verifier"]
        patch_diff = raw_patch.decode("utf-8", errors="replace") if raw_patch is not None else None

        raw_atif = await self._read(f"{prefix}/atif.json")
        source: TraceSource
        if raw_atif is not None:
            source = "atif"
            atif = await asyncio.to_thread(_decode_object, raw_atif, "atif.json")
            latencies = await self._event_latencies(f"{prefix}/events.jsonl")
            request = await self._with_trial_context(request)
            spans = await asyncio.to_thread(
                parse_atif_to_spans,
                atif,
                request,
                verifier,
                patch_diff,
                latencies,
                execution=execution,
            )
        elif (raw_events := await self._read(f"{prefix}/events.jsonl")) is not None:
            source = "events"
            events = await asyncio.to_thread(_decode_events, raw_events)
            request = await self._with_trial_context(request)
            spans = await asyncio.to_thread(
                parse_events_to_spans, events, request, verifier, patch_diff, execution=execution
            )
        else:
            source = "fallback"
            request = await self._with_trial_context(request)
            spans = await asyncio.to_thread(
                build_fallback_spans,
                request,
                execution=execution,
                verifier=verifier,
                patch_diff=patch_diff,
            )

        payload_count, payload_key = await self._writer.write_trace(
            trial_id=request.trial_id,
            attempt=request.attempt,
            artifact_prefix=request.artifact_prefix,
            spans=spans,
            lease_owner=request.lease_owner,
            expected_status=request.expected_status,
        )
        root = next((span for span in spans if span.span_type == SpanType.TRIAL), None)
        exit_code = (
            root.attributes.get("prismeval.exit_code") if root is not None else request.exit_code
        )
        turn_count = (
            int(root.attributes.get("prismeval.turn_count") or 0) if root is not None else 0
        )
        return TraceIngestResult(
            trial_id=request.trial_id,
            trace_id=make_trace_id(request.trial_id),
            attempt=request.attempt,
            source=source,
            span_count=len(spans),
            payload_count=payload_count,
            payload_key=payload_key,
            duration_ms=root.latency_ms if root is not None else request.duration_ms,
            exit_code=exit_code if isinstance(exit_code, int) else request.exit_code,
            input_tokens=root.input_tokens if root is not None else 0,
            output_tokens=root.output_tokens if root is not None else 0,
            cache_read_tokens=root.cache_read_tokens if root is not None else 0,
            cost_usd=root.cost_usd if root is not None else Decimal("0"),
            turn_count=turn_count,
        )

    async def _with_trial_context(self, request: TraceIngestRequest) -> TraceIngestRequest:
        fields = (
            "duration_ms",
            "exit_code",
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cost_usd",
            "turn_count",
            "error_type",
            "error_message",
        )
        unset = set(fields) - request.model_fields_set
        if request.started_at is not None and not unset:
            return request
        async with self._session_factory() as session:
            trial = await session.scalar(
                select(Trial).where(Trial.id == request.trial_id, Trial.attempt == request.attempt)
            )
        if trial is None:
            return request
        update = {
            field: getattr(trial, field) for field in unset if getattr(trial, field) is not None
        }
        return request.model_copy(
            update={**update, "started_at": request.started_at or trial.started_at}
        )

    async def _event_latencies(self, key: str) -> dict[int, int]:
        try:
            raw = await self._read(key)
            if raw is not None:
                return event_latencies(await asyncio.to_thread(_decode_events, raw))
        except (StorageError, TraceParseError):
            logger.debug("Skipping event latency enrichment", exc_info=True)
        return {}

    async def _read(self, key: str) -> bytes | None:
        try:
            return await self._artifact_store.get_bytes(key)
        except ArtifactNotFoundError:
            return None

    @staticmethod
    async def _decode_optional(raw: bytes | None, artifact: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(_decode_object, raw, artifact) if raw is not None else None
