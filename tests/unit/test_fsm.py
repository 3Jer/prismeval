from __future__ import annotations

from itertools import product

import pytest

from prismeval.db.enums import EvalRunStatus as Run
from prismeval.db.enums import TrialStatus as Trial
from prismeval.errors import InvalidStateTransitionError
from prismeval.scheduler.fsm import (
    can_transition_trial,
    compute_run_status,
    is_run_terminal,
    is_trial_terminal,
    resolve_retry_or_fail,
    validate_trial_transition,
)

ALLOWED = {
    Trial.PENDING: {Trial.RUNNING, Trial.CANCELLED},
    Trial.RUNNING: {Trial.GRADING, Trial.PENDING, Trial.FAILED, Trial.TIMEOUT, Trial.CANCELLED},
    Trial.GRADING: {Trial.SUCCEEDED, Trial.PENDING, Trial.FAILED, Trial.CANCELLED},
}


@pytest.mark.parametrize(("source", "target"), list(product(Trial, repeat=2)))
def test_transition_matrix(source: Trial, target: Trial) -> None:
    expected = target in ALLOWED.get(source, set())
    assert can_transition_trial(source, target) is expected
    assert is_trial_terminal(source) is (source not in ALLOWED)
    if expected:
        validate_trial_transition(source, target)
    else:
        with pytest.raises(InvalidStateTransitionError):
            validate_trial_transition(source, target)


@pytest.mark.parametrize(
    ("source", "target"),
    [
        (Trial.PENDING, Trial.RUNNING),
        (Trial.RUNNING, Trial.PENDING),
        (Trial.GRADING, Trial.PENDING),
    ],
)
def test_attempt_limit(source: Trial, target: Trial) -> None:
    validate_trial_transition(source, target, attempt=2, max_attempts=3)
    with pytest.raises(InvalidStateTransitionError):
        validate_trial_transition(source, target, attempt=3, max_attempts=3)


def test_resolve_retry_or_fail() -> None:
    assert resolve_retry_or_fail(Trial.RUNNING, attempt=2, max_attempts=3) == Trial.PENDING
    assert resolve_retry_or_fail(Trial.GRADING, attempt=3, max_attempts=3) == Trial.FAILED
    with pytest.raises(InvalidStateTransitionError):
        resolve_retry_or_fail(Trial.SUCCEEDED, attempt=1, max_attempts=3)


@pytest.mark.parametrize(
    ("current", "counts", "expected"),
    [
        (Run.PENDING, {Trial.PENDING: 2}, Run.PENDING),
        (Run.PENDING, {Trial.PENDING: 1, Trial.RUNNING: 1}, Run.RUNNING),
        (Run.RUNNING, {Trial.PENDING: 1, Trial.FAILED: 1}, Run.RUNNING),
        (Run.RUNNING, {Trial.FAILED: 1, Trial.TIMEOUT: 1}, Run.COMPLETED),
        (Run.CANCELLED, {Trial.SUCCEEDED: 2}, Run.CANCELLED),
        (Run.COMPLETED, {Trial.PENDING: 1}, Run.COMPLETED),
        (Run.FAILED, {}, Run.FAILED),
    ],
)
def test_run_aggregation(current: Run, counts: dict[Trial, int], expected: Run) -> None:
    assert compute_run_status(current, counts) == expected
    assert is_run_terminal(current) is (current in {Run.COMPLETED, Run.FAILED, Run.CANCELLED})
