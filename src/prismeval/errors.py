from __future__ import annotations


class PrismEvalError(Exception):
    """Base class for PrismEval domain errors."""


class NotFoundError(PrismEvalError):
    pass


class ConflictError(PrismEvalError):
    pass


class ValidationError(PrismEvalError):
    pass


class StorageError(PrismEvalError):
    pass


class ArtifactPathError(StorageError):
    pass


class ArtifactNotFoundError(StorageError):
    pass


class InvalidStateTransitionError(PrismEvalError):
    pass


class LeaseLostError(PrismEvalError):
    pass


class RateLimitExceededError(PrismEvalError):
    pass


class ExecutionTimeoutError(PrismEvalError):
    pass


class RetryableExecutionError(PrismEvalError):
    pass


class FatalExecutionError(PrismEvalError):
    pass


class RunnerNotFoundError(FatalExecutionError):
    pass


class TraceParseError(PrismEvalError):
    pass


class GradingError(PrismEvalError):
    pass
