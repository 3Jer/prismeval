from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prismeval.db.enums import TrialStatus
from prismeval.db.models import GradeResult, Trial
from prismeval.errors import LeaseLostError, NotFoundError

from .base import GradeItem, GradeRecord


class GradeWriter:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def write_grades(
        self,
        *,
        trial_id: UUID,
        items: Sequence[GradeItem],
        attempt: int | None = None,
        lease_owner: str | None = None,
        expected_status: TrialStatus | None = None,
    ) -> list[GradeRecord]:
        fenced = lease_owner is not None or expected_status is not None
        async with self._session_factory() as session, session.begin():
            locked = await session.scalar(
                select(Trial.id).where(Trial.id == trial_id).with_for_update()
            )
            if fenced:
                await self._validate_lease(session, trial_id, attempt, lease_owner, expected_status)
            elif locked is None:
                raise NotFoundError(f"Trial {trial_id} not found")

            await session.execute(delete(GradeResult).where(GradeResult.trial_id == trial_id))
            records = []
            if items:
                result = await session.scalars(
                    insert(GradeResult).returning(GradeResult),
                    [{"trial_id": trial_id, **item.model_dump(mode="json")} for item in items],
                )
                records = [GradeRecord.model_validate(row) for row in result]
            if fenced:
                await self._validate_lease(session, trial_id, attempt, lease_owner, expected_status)
        return records

    @staticmethod
    async def _validate_lease(
        session: AsyncSession,
        trial_id: UUID,
        attempt: int | None,
        lease_owner: str | None,
        expected_status: TrialStatus | None,
    ) -> None:
        if (
            attempt is not None
            and lease_owner is not None
            and expected_status == TrialStatus.GRADING
        ):
            valid = await session.scalar(
                select(Trial.id).where(
                    Trial.id == trial_id,
                    Trial.attempt == attempt,
                    Trial.lease_owner == lease_owner,
                    Trial.status == expected_status,
                    Trial.lease_expires_at > func.now(),
                    Trial.lease_expires_at > func.clock_timestamp(),
                )
            )
            if valid is not None:
                return
        raise LeaseLostError(f"Grade write rejected by lease fencing for Trial {trial_id}")
