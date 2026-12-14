from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from itertools import batched
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from prismeval.db.enums import EvalRunStatus, RunnerType, TrialStatus
from prismeval.db.models import Case, EvalRun, JsonObject, Trial
from prismeval.db.types import db_clock_now, db_now, db_now_plus_seconds
from prismeval.errors import (
    ConflictError,
    InvalidStateTransitionError,
    LeaseLostError,
    NotFoundError,
)

from .fsm import (
    ACTIVE_TRIAL_STATUSES,
    compute_run_status,
    is_run_terminal,
    is_trial_terminal,
    resolve_retry_or_fail,
    validate_trial_transition,
)


@dataclass(frozen=True, slots=True)
class ClaimedTrial:
    trial_id: UUID
    run_id: UUID
    case_id: UUID
    case_external_id: str
    case_title: str
    case_prompt: str
    case_input_payload: JsonObject
    case_grader_config: JsonObject
    sample_index: int
    attempt: int
    max_attempts: int
    lease_owner: str
    lease_expires_at: datetime
    artifact_prefix: str
    runner_type: RunnerType
    agent_name: str
    agent_version: str
    agent_config: JsonObject
    timeout_seconds: int
    run_started_transition: bool


@dataclass(frozen=True, slots=True)
class HeartbeatResult:
    lease_expires_at: datetime
    run_cancelled: bool


@dataclass(frozen=True, slots=True)
class TrialMetrics:
    exit_code: int | None = None
    duration_ms: int | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: Decimal = Decimal("0")
    turn_count: int = 0


@dataclass(frozen=True, slots=True)
class RunProgress:
    run_id: UUID
    status: EvalRunStatus
    total_trials: int
    counts: dict[TrialStatus, int]
    started_at: datetime | None
    completed_at: datetime | None
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class TransitionResult:
    trial: Trial
    progress: RunProgress
    run_status_changed: bool


@dataclass(frozen=True, slots=True)
class ReclaimedTrial:
    trial_id: UUID
    run_id: UUID
    case_id: UUID
    sample_index: int
    previous_status: TrialStatus
    new_status: TrialStatus
    attempt: int
    max_attempts: int
    previous_lease_owner: str | None
    artifact_prefix: str
    error_type: str | None
    progress: RunProgress
    run_status_changed: bool
    runner_type: RunnerType | None = None


class SchedulerStore:
    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], *, run_id: UUID | None = None
    ) -> None:
        self._sessions = session_factory
        self._run_id = run_id

    async def claim_next_trial(
        self,
        worker_id: str,
        lease_seconds: float,
        *,
        runner_types: Sequence[RunnerType] | None = None,
    ) -> ClaimedTrial | None:
        eligible = select(EvalRun.id).where(
            EvalRun.status.in_((EvalRunStatus.PENDING, EvalRunStatus.RUNNING))
        )
        if runner_types is not None:
            eligible = eligible.where(EvalRun.runner_type.in_(runner_types))
        if self._run_id is not None:
            eligible = eligible.where(EvalRun.id == self._run_id)

        async with self._sessions.begin() as session:
            # A locking join would also lock the parent Run and Case in InnoDB.
            eligible_run_ids = list(await session.scalars(eligible))
            if not eligible_run_ids:
                return None
            trial = await session.scalar(
                select(Trial)
                .where(
                    Trial.status == TrialStatus.PENDING,
                    Trial.attempt < Trial.max_attempts,
                    Trial.run_id.in_(eligible_run_ids),
                )
                .order_by(Trial.created_at, Trial.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if trial is None:
                return None
            validate_trial_transition(
                trial.status,
                TrialStatus.RUNNING,
                attempt=trial.attempt,
                max_attempts=trial.max_attempts,
            )
            run = await session.get(EvalRun, trial.run_id)
            case = await session.get(Case, trial.case_id)
            if run is None or case is None or run.status == EvalRunStatus.CANCELLED:
                return None

            run_started_transition = False
            if run.status == EvalRunStatus.PENDING:
                result = await session.execute(
                    update(EvalRun)
                    .where(EvalRun.id == run.id, EvalRun.status == EvalRunStatus.PENDING)
                    .values(
                        status=EvalRunStatus.RUNNING,
                        started_at=func.coalesce(EvalRun.started_at, db_now()),
                        updated_at=db_now(),
                    )
                )
                run_started_transition = result.rowcount > 0
                if not run_started_transition:
                    current_status = await session.scalar(
                        select(EvalRun.status).where(EvalRun.id == run.id)
                    )
                    if current_status == EvalRunStatus.CANCELLED:
                        return None

            await session.execute(
                update(Trial)
                .where(Trial.id == trial.id)
                .values(
                    status=TrialStatus.RUNNING,
                    attempt=Trial.attempt + 1,
                    lease_owner=worker_id,
                    lease_expires_at=db_now_plus_seconds(lease_seconds),
                    last_heartbeat_at=db_now(),
                    started_at=db_now(),
                    updated_at=db_now(),
                    finished_at=None,
                    error_type=None,
                    error_message=None,
                    **asdict(TrialMetrics()),
                )
            )
            expires, new_attempt = (
                await session.execute(
                    select(Trial.lease_expires_at, Trial.attempt).where(Trial.id == trial.id)
                )
            ).one()
            return ClaimedTrial(
                trial_id=trial.id,
                run_id=run.id,
                case_id=case.id,
                case_external_id=case.external_id,
                case_title=case.title,
                case_prompt=case.prompt,
                case_input_payload=case.input_payload,
                case_grader_config=case.grader_config,
                sample_index=trial.sample_index,
                attempt=new_attempt,
                max_attempts=trial.max_attempts,
                lease_owner=worker_id,
                lease_expires_at=expires,
                artifact_prefix=trial.artifact_prefix,
                runner_type=run.runner_type,
                agent_name=run.agent_name,
                agent_version=run.agent_version,
                agent_config=run.agent_config,
                timeout_seconds=run.timeout_seconds,
                run_started_transition=run_started_transition,
            )

    async def heartbeat(
        self,
        trial_id: UUID,
        *,
        worker_id: str,
        attempt: int,
        expected_status: TrialStatus,
        lease_seconds: float,
    ) -> HeartbeatResult:
        fence = _fence(trial_id, worker_id, attempt, expected_status)
        async with self._sessions.begin() as session:
            # UPDATE can qualify an unchanged row before waiting for its lock.
            # Recheck the expiry in a separate statement with the lock already held.
            locked = await session.scalar(select(Trial.id).where(*fence).with_for_update())
            if locked is None:
                raise _lease_lost(trial_id, worker_id, attempt)
            result = await session.execute(
                update(Trial)
                .where(*fence)
                .values(
                    lease_expires_at=db_now_plus_seconds(lease_seconds),
                    last_heartbeat_at=db_clock_now(),
                    updated_at=db_clock_now(),
                )
            )
            if result.rowcount != 1:
                raise _lease_lost(trial_id, worker_id, attempt)
            expires, run_id = (
                await session.execute(
                    select(Trial.lease_expires_at, Trial.run_id).where(Trial.id == trial_id)
                )
            ).one()
            run_status = await session.scalar(select(EvalRun.status).where(EvalRun.id == run_id))
            return HeartbeatResult(expires, run_status == EvalRunStatus.CANCELLED)

    async def transition_trial(
        self,
        trial_id: UUID,
        *,
        worker_id: str,
        attempt: int,
        from_status: TrialStatus,
        to_status: TrialStatus,
        lease_seconds: float | None = None,
        metrics: TrialMetrics | None = None,
        error_type: str | None = None,
        error_message: str | None = None,
    ) -> TransitionResult:
        validate_trial_transition(from_status, to_status, attempt=attempt)
        fence = _fence(trial_id, worker_id, attempt, from_status)
        async with self._sessions.begin() as session:
            row = (
                await session.execute(
                    select(Trial.run_id, Trial.max_attempts).where(*fence).with_for_update()
                )
            ).one_or_none()
            if row is None:
                raise _lease_lost(trial_id, worker_id, attempt)
            run_id, max_attempts = row
            if to_status != TrialStatus.GRADING:
                # Lock Trial before Run. Cancellation takes Run first and skips locked Trials.
                run = await self._get_run(session, run_id, lock=True)
                if run.status == EvalRunStatus.CANCELLED:
                    to_status = TrialStatus.CANCELLED
                    error_type = "RunCancelled"
                    error_message = None
                validate_trial_transition(
                    from_status,
                    to_status,
                    attempt=attempt,
                    max_attempts=max_attempts,
                )
            values = _transition_values(to_status, error_type, error_message)
            if to_status == TrialStatus.GRADING and lease_seconds is not None:
                values.update(
                    lease_expires_at=db_now_plus_seconds(lease_seconds),
                    last_heartbeat_at=db_clock_now(),
                    updated_at=db_clock_now(),
                )
            if metrics is not None:
                values.update(asdict(metrics))
            result = await session.execute(update(Trial).where(*fence).values(**values))
            if result.rowcount != 1:
                raise _lease_lost(trial_id, worker_id, attempt)
            trial = await session.scalar(
                select(Trial).where(Trial.id == trial_id).execution_options(populate_existing=True)
            )
            assert trial is not None
            if to_status == TrialStatus.GRADING:
                run = await self._get_run(session, trial.run_id)
            counts = await self._counts(session, trial.run_id)
            changed = is_trial_terminal(to_status) and await self._reconcile_run_status(
                session, run, counts
            )
            progress = _progress(run, counts)
            session.expunge(trial)
            return TransitionResult(trial, progress, changed)

    async def reclaim_expired_leases(self, limit: int = 50) -> list[ReclaimedTrial]:
        if limit <= 0:
            return []
        run_filter = () if self._run_id is None else (Trial.run_id == self._run_id,)
        async with self._sessions.begin() as session:
            trials = list(
                await session.scalars(
                    select(Trial)
                    .where(
                        Trial.status.in_(ACTIVE_TRIAL_STATUSES),
                        Trial.lease_expires_at < db_now(),
                        *run_filter,
                    )
                    .order_by(Trial.lease_expires_at, Trial.id)
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            )
            if len(trials) < limit:
                # A claim can roll back after cancel_run skipped its locked PENDING row.
                cancelled = select(EvalRun.id).where(EvalRun.status == EvalRunStatus.CANCELLED)
                if self._run_id is not None:
                    cancelled = cancelled.where(EvalRun.id == self._run_id)
                cancelled_run_ids = list(await session.scalars(cancelled))
                if cancelled_run_ids:
                    trials.extend(
                        await session.scalars(
                            select(Trial)
                            .where(
                                Trial.status == TrialStatus.PENDING,
                                Trial.run_id.in_(cancelled_run_ids),
                            )
                            .order_by(Trial.created_at, Trial.id)
                            .limit(limit - len(trials))
                            .with_for_update(skip_locked=True)
                        )
                    )
            if not trials:
                return []

            runs = {
                run_id: await self._get_run(session, run_id, lock=True)
                for run_id in sorted({trial.run_id for trial in trials})
            }
            transitions = []
            for trial in trials:
                previous_status, previous_owner = trial.status, trial.lease_owner
                if runs[trial.run_id].status == EvalRunStatus.CANCELLED:
                    target, error_type = TrialStatus.CANCELLED, "RunCancelled"
                else:
                    target = resolve_retry_or_fail(
                        previous_status, attempt=trial.attempt, max_attempts=trial.max_attempts
                    )
                    error_type = (
                        "LeaseExpired" if target == TrialStatus.PENDING else "LeaseExpiredExhausted"
                    )
                validate_trial_transition(
                    previous_status,
                    target,
                    attempt=trial.attempt,
                    max_attempts=trial.max_attempts,
                )
                await session.execute(
                    update(Trial)
                    .where(Trial.id == trial.id)
                    .values(
                        _transition_values(target, error_type, None) | {"last_heartbeat_at": None}
                    )
                    .execution_options(synchronize_session=False)
                )
                transitions.append((trial, previous_status, previous_owner, target, error_type))

            summaries = {}
            for run_id, run in runs.items():
                counts = await self._counts(session, run_id)
                changed = await self._reconcile_run_status(session, run, counts)
                summaries[run_id] = (_progress(run, counts), changed)

            reclaimed = []
            for trial, previous_status, previous_owner, target, error_type in transitions:
                progress, changed = summaries[trial.run_id]
                reclaimed.append(
                    ReclaimedTrial(
                        trial_id=trial.id,
                        run_id=trial.run_id,
                        case_id=trial.case_id,
                        sample_index=trial.sample_index,
                        previous_status=previous_status,
                        new_status=target,
                        attempt=trial.attempt,
                        max_attempts=trial.max_attempts,
                        previous_lease_owner=previous_owner,
                        artifact_prefix=trial.artifact_prefix,
                        error_type=error_type,
                        progress=progress,
                        run_status_changed=changed,
                        runner_type=runs[trial.run_id].runner_type,
                    )
                )
                summaries[trial.run_id] = (progress, False)
            return reclaimed

    async def cancel_run(self, run_id: UUID) -> tuple[EvalRun, int, RunProgress]:
        async with self._sessions.begin() as session:
            run = await self._get_run(session, run_id, lock=True)
            if is_run_terminal(run.status):
                raise ConflictError(f"Run {run_id} is already {run.status}")
            await self._set_run_status(session, run, EvalRunStatus.CANCELLED)

            validate_trial_transition(TrialStatus.PENDING, TrialStatus.CANCELLED)
            pending_ids = list(
                await session.scalars(
                    select(Trial.id)
                    .where(Trial.run_id == run_id, Trial.status == TrialStatus.PENDING)
                    .with_for_update(skip_locked=True)
                )
            )
            cancelled_count = 0
            for batch in batched(pending_ids, 1000):
                result = await session.execute(
                    update(Trial)
                    .where(Trial.id.in_(batch))
                    .values(**_transition_values(TrialStatus.CANCELLED, "RunCancelled", None))
                )
                cancelled_count += result.rowcount
            progress = _progress(run, await self._counts(session, run_id))
            session.expunge(run)
            return run, cancelled_count, progress

    async def get_run_progress(self, run_id: UUID) -> RunProgress:
        async with self._sessions() as session:
            # Use a single statement so the status and counts share a snapshot.
            rows = (
                await session.execute(
                    select(EvalRun, Trial.status, func.count(Trial.id))
                    .outerjoin(Trial, Trial.run_id == EvalRun.id)
                    .where(EvalRun.id == run_id)
                    .group_by(EvalRun.id, Trial.status)
                )
            ).all()
            if not rows:
                raise NotFoundError(f"Run {run_id} not found")
            return _progress(rows[0][0], {status: count for _, status, count in rows if status})

    @staticmethod
    async def _get_run(session: AsyncSession, run_id: UUID, *, lock: bool = False) -> EvalRun:
        run = await session.get(EvalRun, run_id, with_for_update=lock)
        if run is None:
            raise NotFoundError(f"Run {run_id} not found")
        return run

    @staticmethod
    async def _counts(session: AsyncSession, run_id: UUID) -> dict[TrialStatus, int]:
        rows = await session.execute(
            select(Trial.status, func.count()).where(Trial.run_id == run_id).group_by(Trial.status)
        )
        return {status: count for status, count in rows}

    @staticmethod
    async def _set_run_status(session: AsyncSession, run: EvalRun, status: EvalRunStatus) -> None:
        values = {"status": status, "updated_at": db_now()}
        if is_run_terminal(status):
            values["completed_at"] = db_now()
        await session.execute(update(EvalRun).where(EvalRun.id == run.id).values(**values))
        await session.refresh(run)

    async def _reconcile_run_status(
        self, session: AsyncSession, run: EvalRun, counts: dict[TrialStatus, int]
    ) -> bool:
        status = compute_run_status(run.status, counts)
        if status == run.status:
            return False
        await self._set_run_status(session, run, status)
        return True


def _fence(
    trial_id: UUID, worker_id: str, attempt: int, status: TrialStatus
) -> tuple[ColumnElement[bool], ...]:
    if status not in ACTIVE_TRIAL_STATUSES:
        raise InvalidStateTransitionError(f"Cannot perform a leased operation in state {status}")
    return (
        Trial.id == trial_id,
        Trial.status == status,
        Trial.lease_owner == worker_id,
        Trial.attempt == attempt,
        Trial.lease_expires_at > db_now(),
        # NOW(6) is fixed at statement start, which can precede a wait for a row lock.
        Trial.lease_expires_at > db_clock_now(),
    )


def _lease_lost(trial_id: UUID, worker_id: str, attempt: int) -> LeaseLostError:
    return LeaseLostError(f"Worker {worker_id} no longer owns trial {trial_id} attempt {attempt}")


def _transition_values(
    status: TrialStatus, error_type: str | None, error_message: str | None
) -> JsonObject:
    values = dict(
        status=status,
        updated_at=db_now(),
        error_type=error_type,
        error_message=error_message,
    )
    if status != TrialStatus.GRADING:
        values.update(lease_owner=None, lease_expires_at=None)
    if status == TrialStatus.PENDING:
        values["last_heartbeat_at"] = None
    elif is_trial_terminal(status):
        values["finished_at"] = db_now()
    return values


def _progress(run: EvalRun, counts: dict[TrialStatus, int]) -> RunProgress:
    return RunProgress(
        run.id,
        run.status,
        run.total_trials,
        {status: counts.get(status, 0) for status in TrialStatus},
        run.started_at,
        run.completed_at,
        run.updated_at,
    )
