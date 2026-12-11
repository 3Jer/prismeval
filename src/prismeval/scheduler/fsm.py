from __future__ import annotations

from collections.abc import Mapping

from prismeval.db.enums import EvalRunStatus, TrialStatus
from prismeval.errors import InvalidStateTransitionError

TERMINAL_TRIAL_STATUSES = frozenset(
    {TrialStatus.SUCCEEDED, TrialStatus.FAILED, TrialStatus.TIMEOUT, TrialStatus.CANCELLED}
)
ACTIVE_TRIAL_STATUSES = frozenset({TrialStatus.RUNNING, TrialStatus.GRADING})
TERMINAL_RUN_STATUSES = frozenset(
    {EvalRunStatus.COMPLETED, EvalRunStatus.FAILED, EvalRunStatus.CANCELLED}
)

_ALLOWED = {
    TrialStatus.PENDING: frozenset({TrialStatus.RUNNING, TrialStatus.CANCELLED}),
    TrialStatus.RUNNING: frozenset(
        {
            TrialStatus.GRADING,
            TrialStatus.PENDING,
            TrialStatus.FAILED,
            TrialStatus.TIMEOUT,
            TrialStatus.CANCELLED,
        }
    ),
    TrialStatus.GRADING: frozenset(
        {TrialStatus.SUCCEEDED, TrialStatus.PENDING, TrialStatus.FAILED, TrialStatus.CANCELLED}
    ),
}


def can_transition_trial(from_status: TrialStatus, to_status: TrialStatus) -> bool:
    return to_status in _ALLOWED.get(from_status, ())


def validate_trial_transition(
    from_status: TrialStatus,
    to_status: TrialStatus,
    *,
    attempt: int | None = None,
    max_attempts: int | None = None,
) -> None:
    if not can_transition_trial(from_status, to_status):
        raise InvalidStateTransitionError(
            f"Trial cannot transition from {from_status} to {to_status}"
        )
    if (
        attempt is not None
        and max_attempts is not None
        and attempt >= max_attempts
        and (
            to_status == TrialStatus.PENDING
            or from_status == TrialStatus.PENDING
            and to_status == TrialStatus.RUNNING
        )
    ):
        raise InvalidStateTransitionError(f"Trial has exhausted its {max_attempts} attempts")


def is_trial_terminal(status: TrialStatus) -> bool:
    return status in TERMINAL_TRIAL_STATUSES


def is_run_terminal(status: EvalRunStatus) -> bool:
    return status in TERMINAL_RUN_STATUSES


def resolve_retry_or_fail(
    current_status: TrialStatus, *, attempt: int, max_attempts: int
) -> TrialStatus:
    target = TrialStatus.PENDING if attempt < max_attempts else TrialStatus.FAILED
    validate_trial_transition(current_status, target, attempt=attempt, max_attempts=max_attempts)
    return target


def compute_run_status(
    current_status: EvalRunStatus, counts: Mapping[TrialStatus, int]
) -> EvalRunStatus:
    if is_run_terminal(current_status):
        return current_status
    if not any(counts.get(state, 0) for state in (*ACTIVE_TRIAL_STATUSES, TrialStatus.PENDING)):
        return EvalRunStatus.COMPLETED
    if any(counts.get(state, 0) for state in ACTIVE_TRIAL_STATUSES | TERMINAL_TRIAL_STATUSES):
        return EvalRunStatus.RUNNING
    return EvalRunStatus.PENDING
