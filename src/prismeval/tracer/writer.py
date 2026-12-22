from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from contextlib import suppress
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prismeval.db.enums import SpanType, TrialStatus
from prismeval.db.models import TraceSpan, Trial
from prismeval.db.types import db_clock_now, db_now
from prismeval.errors import ArtifactNotFoundError, LeaseLostError, NotFoundError
from prismeval.storage.base import ArtifactStore

from .schema import SpanRecord, attempt_prefix


def _prepare_rows(
    spans: Sequence[SpanRecord],
    trial_id: UUID,
) -> tuple[list[dict[str, Any]], dict[int, bytes]]:
    rows: list[dict[str, Any]] = []
    payloads: dict[int, bytes] = {}
    for span in spans:
        if span.cold_payload is not None:
            envelope = {
                "schema_version": 1,
                "span_id": span.span_id,
                "span_type": span.span_type.value,
                "data": span.cold_payload,
            }
            payloads[len(rows)] = json.dumps(envelope, ensure_ascii=True, allow_nan=False).encode()
        rows.append(
            {
                **span.model_dump(exclude={"cold_payload"}),
                "trial_id": trial_id,
                "payload_ref": None,
            }
        )
    return rows, payloads


def _attach_payload_refs(
    rows: list[dict[str, Any]],
    payloads: dict[int, bytes],
    key: str,
    existing: bytes,
) -> bytes | None:
    lines = existing.splitlines()
    line_numbers = {line: number for number, line in enumerate(lines, 1)}
    appended = []
    for index, line in payloads.items():
        number = line_numbers.get(line)
        if number is None:
            appended.append(line)
            number = len(lines) + len(appended)
            line_numbers[line] = number
        rows[index]["payload_ref"] = f"{key}#L{number}"
    if not appended:
        return None
    if existing and not existing.endswith(b"\n"):
        existing += b"\n"
    # Keep committed line numbers valid even if the subsequent database commit fails.
    return existing + b"\n".join(appended) + b"\n"


class TraceWriter:
    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], artifact_store: ArtifactStore
    ) -> None:
        self._session_factory = session_factory
        self._artifact_store = artifact_store

    async def write_trace(
        self,
        *,
        trial_id: UUID,
        attempt: int,
        artifact_prefix: str,
        spans: Sequence[SpanRecord],
        lease_owner: str | None = None,
        expected_status: TrialStatus | None = None,
    ) -> tuple[int, str | None]:
        key = f"{attempt_prefix(artifact_prefix, attempt)}/trace_payloads.jsonl"
        rows, payloads = await asyncio.to_thread(_prepare_rows, spans, trial_id)
        async with self._session_factory() as session, session.begin():
            current_cost = await self._lock_trial(
                session, trial_id, attempt, lease_owner, expected_status
            )
            data = None
            if payloads:
                existing = await self._read_payload(key)
                data = await asyncio.to_thread(_attach_payload_refs, rows, payloads, key, existing)
            await session.execute(delete(TraceSpan).where(TraceSpan.trial_id == trial_id))
            if rows:
                await session.execute(insert(TraceSpan), rows)
            if data is not None:
                # Hold the row lock while the atomic filesystem operation is in flight.
                # If cancelled, the database can roll back once the file is stable.
                persist = asyncio.create_task(self._artifact_store.put_bytes(key, data))
                cancellation = None
                while True:
                    try:
                        await asyncio.shield(persist)
                        break
                    except asyncio.CancelledError as exc:
                        if persist.cancelled():
                            raise
                        cancellation = exc
                if cancellation is not None:
                    raise cancellation
            if lease_owner is not None or expected_status is not None:
                estimate = None
                if current_cost == 0 and expected_status == TrialStatus.GRADING:
                    root = next((s for s in spans if s.span_type == SpanType.TRIAL), None)
                    if root and root.attributes.get("prismeval.cost_source") == "estimated":
                        estimate = root.cost_usd
                await self._check_lease_and_apply_estimate(
                    session, trial_id, attempt, lease_owner, expected_status, estimate
                )
            await session.commit()
        return len(payloads), key if payloads else None

    @staticmethod
    async def _lock_trial(
        session: AsyncSession,
        trial_id: UUID,
        attempt: int,
        lease_owner: str | None,
        expected_status: TrialStatus | None,
    ) -> Decimal:
        locked = await session.scalar(
            select(Trial.cost_usd).where(Trial.id == trial_id).with_for_update()
        )
        if lease_owner is None and expected_status is None:
            if locked is None:
                raise NotFoundError(f"Trial {trial_id} not found")
        else:
            await TraceWriter._check_lease_and_apply_estimate(
                session, trial_id, attempt, lease_owner, expected_status
            )
        return locked

    @staticmethod
    async def _check_lease_and_apply_estimate(
        session: AsyncSession,
        trial_id: UUID,
        attempt: int,
        lease_owner: str | None,
        expected_status: TrialStatus | None,
        estimate: Decimal | None = None,
    ) -> None:
        if lease_owner is not None and expected_status is not None:
            # The row lock may have blocked, and publishing cold data takes time.
            fence = (
                Trial.id == trial_id,
                Trial.lease_owner == lease_owner,
                Trial.attempt == attempt,
                Trial.status == expected_status,
                Trial.lease_expires_at > db_now(),
                Trial.lease_expires_at > db_clock_now(),
            )
            if estimate is not None and estimate > 0:
                result = await session.execute(
                    update(Trial).where(*fence, Trial.cost_usd == 0).values(cost_usd=estimate)
                )
                if result.rowcount == 1:
                    return
            elif await session.scalar(select(Trial.id).where(*fence)) is not None:
                return
        raise LeaseLostError(f"Trace write rejected by lease fencing for Trial {trial_id}")

    async def _read_payload(self, key: str) -> bytes:
        with suppress(ArtifactNotFoundError):
            return await self._artifact_store.get_bytes(key)
        return b""
