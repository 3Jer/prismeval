from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, query_expression

from .base import Base
from .enums import EvalRunStatus, GradeDimension, RunnerType, SpanStatus, SpanType, TrialStatus


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)  # noqa: UP017


def _enum_type[E: StrEnum](enum: type[E], name: str) -> Enum:
    return Enum(
        enum,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=32,
        values_callable=lambda members: [member.value for member in members],
    )


type JsonObject = dict[str, Any]
PrimaryKey = Annotated[UUID, mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)]
Timestamp = Annotated[datetime, mapped_column(DateTime(timezone=True))]
CreatedTimestamp = Annotated[
    datetime, mapped_column(DateTime(timezone=True), default=_utc_now, server_default=func.now())
]
UpdatedTimestamp = Annotated[
    datetime,
    mapped_column(
        DateTime(timezone=True), default=_utc_now, server_default=func.now(), onupdate=_utc_now
    ),
]
JsonDict = Annotated[JsonObject, mapped_column(JSONB, default=dict, server_default=text("'{}'"))]
ZeroInt = Annotated[int, mapped_column(default=0, server_default=text("0"))]
Cost = Annotated[
    Decimal, mapped_column(Numeric(12, 6), default=Decimal(0), server_default=text("0"))
]


class Dataset(Base):
    __tablename__ = "datasets"
    __table_args__ = (UniqueConstraint("name", "version"),)

    id: Mapped[PrimaryKey]
    name: Mapped[str] = mapped_column(String(128))
    version: Mapped[str] = mapped_column(String(64))
    description: Mapped[str | None] = mapped_column(Text)
    metadata_: Mapped[JsonDict] = mapped_column("metadata")
    created_at: Mapped[CreatedTimestamp]
    updated_at: Mapped[UpdatedTimestamp]
    case_count: Mapped[int] = query_expression()


class Case(Base):
    __tablename__ = "cases"
    __table_args__ = (UniqueConstraint("dataset_id", "external_id"),)

    id: Mapped[PrimaryKey]
    dataset_id: Mapped[UUID] = mapped_column(
        ForeignKey("datasets.id", ondelete="CASCADE"), index=True
    )
    external_id: Mapped[str] = mapped_column(String(128))
    title: Mapped[str] = mapped_column(String(256))
    prompt: Mapped[str] = mapped_column(Text)
    input_payload: Mapped[JsonDict]
    grader_config: Mapped[JsonDict]
    tags: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default=text("'[]'"))
    created_at: Mapped[CreatedTimestamp]
    updated_at: Mapped[UpdatedTimestamp]


class EvalRun(Base):
    __tablename__ = "eval_runs"
    __table_args__ = (
        CheckConstraint("k >= 1", name="k_positive"),
        CheckConstraint("max_attempts >= 1", name="max_attempts_positive"),
        CheckConstraint("timeout_seconds >= 1", name="timeout_seconds_positive"),
        CheckConstraint("total_trials >= 1", name="total_trials_positive"),
    )

    id: Mapped[PrimaryKey]
    name: Mapped[str] = mapped_column(String(256))
    dataset_id: Mapped[UUID] = mapped_column(
        ForeignKey("datasets.id", ondelete="RESTRICT"), index=True
    )
    status: Mapped[EvalRunStatus] = mapped_column(
        _enum_type(EvalRunStatus, "status"),
        default=EvalRunStatus.PENDING,
        server_default=EvalRunStatus.PENDING.value,
        index=True,
    )
    runner_type: Mapped[RunnerType] = mapped_column(_enum_type(RunnerType, "runner_type"))
    agent_name: Mapped[str] = mapped_column(String(128))
    agent_version: Mapped[str] = mapped_column(String(64))
    agent_config: Mapped[JsonDict]
    k: Mapped[int] = mapped_column(default=1, server_default=text("1"))
    max_attempts: Mapped[int] = mapped_column(default=3, server_default=text("3"))
    timeout_seconds: Mapped[int] = mapped_column(default=300, server_default=text("300"))
    total_trials: Mapped[int]
    metadata_: Mapped[JsonDict] = mapped_column("metadata")
    started_at: Mapped[Timestamp | None]
    completed_at: Mapped[Timestamp | None]
    created_at: Mapped[CreatedTimestamp]
    updated_at: Mapped[UpdatedTimestamp]


class Trial(Base):
    __tablename__ = "trials"
    __table_args__ = (
        UniqueConstraint("run_id", "case_id", "sample_index"),
        CheckConstraint("sample_index >= 0", name="sample_index_nonnegative"),
        CheckConstraint("attempt >= 0", name="attempt_nonnegative"),
        CheckConstraint("max_attempts >= 1", name="max_attempts_positive"),
        Index(
            "ix_trials_claim", "status", "created_at", postgresql_where=text("status = 'pending'")
        ),
        Index(
            "ix_trials_lease_reaper",
            "status",
            "lease_expires_at",
            postgresql_where=text("status IN ('running', 'grading')"),
        ),
    )

    id: Mapped[PrimaryKey]
    run_id: Mapped[UUID] = mapped_column(ForeignKey("eval_runs.id", ondelete="CASCADE"), index=True)
    case_id: Mapped[UUID] = mapped_column(ForeignKey("cases.id", ondelete="RESTRICT"), index=True)
    sample_index: Mapped[int]
    status: Mapped[TrialStatus] = mapped_column(
        _enum_type(TrialStatus, "status"),
        default=TrialStatus.PENDING,
        server_default=TrialStatus.PENDING.value,
    )
    attempt: Mapped[ZeroInt]
    max_attempts: Mapped[int] = mapped_column(default=3, server_default=text("3"))
    lease_owner: Mapped[str | None] = mapped_column(String(128))
    lease_expires_at: Mapped[Timestamp | None]
    last_heartbeat_at: Mapped[Timestamp | None]
    artifact_prefix: Mapped[str] = mapped_column(String(512))
    exit_code: Mapped[int | None]
    error_type: Mapped[str | None] = mapped_column(String(128))
    error_message: Mapped[str | None] = mapped_column(Text)
    duration_ms: Mapped[int | None]
    input_tokens: Mapped[ZeroInt]
    output_tokens: Mapped[ZeroInt]
    cache_read_tokens: Mapped[ZeroInt]
    cost_usd: Mapped[Cost]
    turn_count: Mapped[ZeroInt]
    started_at: Mapped[Timestamp | None]
    finished_at: Mapped[Timestamp | None]
    created_at: Mapped[CreatedTimestamp]
    updated_at: Mapped[UpdatedTimestamp]


class TraceSpan(Base):
    __tablename__ = "trace_spans"
    __table_args__ = (
        UniqueConstraint("trial_id", "span_id"),
        Index("ix_trace_spans_trial_started", "trial_id", "started_at"),
    )

    id: Mapped[PrimaryKey]
    trial_id: Mapped[UUID] = mapped_column(ForeignKey("trials.id", ondelete="CASCADE"), index=True)
    trace_id: Mapped[str] = mapped_column(String(32), index=True)
    span_id: Mapped[str] = mapped_column(String(16))
    parent_span_id: Mapped[str | None] = mapped_column(String(16))
    span_type: Mapped[SpanType] = mapped_column(_enum_type(SpanType, "span_type"))
    name: Mapped[str] = mapped_column(String(256))
    status: Mapped[SpanStatus] = mapped_column(
        _enum_type(SpanStatus, "status"),
        default=SpanStatus.UNSET,
        server_default=SpanStatus.UNSET.value,
    )
    model: Mapped[str | None] = mapped_column(String(128))
    tool_name: Mapped[str | None] = mapped_column(String(128))
    started_at: Mapped[CreatedTimestamp]
    ended_at: Mapped[Timestamp | None]
    latency_ms: Mapped[int | None]
    input_tokens: Mapped[ZeroInt]
    output_tokens: Mapped[ZeroInt]
    cache_read_tokens: Mapped[ZeroInt]
    cache_write_tokens: Mapped[ZeroInt]
    cost_usd: Mapped[Cost]
    attributes: Mapped[JsonDict]
    payload_ref: Mapped[str | None] = mapped_column(String(512))
    created_at: Mapped[CreatedTimestamp]


class GradeResult(Base):
    __tablename__ = "grade_results"
    __table_args__ = (
        UniqueConstraint("trial_id", "grader_name", "dimension"),
        CheckConstraint("score >= 0.0 AND score <= 1.0", name="score_range"),
    )

    id: Mapped[PrimaryKey]
    trial_id: Mapped[UUID] = mapped_column(ForeignKey("trials.id", ondelete="CASCADE"), index=True)
    grader_name: Mapped[str] = mapped_column(String(128))
    dimension: Mapped[GradeDimension] = mapped_column(_enum_type(GradeDimension, "dimension"))
    passed: Mapped[bool]
    score: Mapped[float] = mapped_column(Float)
    failure_tag: Mapped[str | None] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(Text)
    details: Mapped[JsonDict]
    created_at: Mapped[CreatedTimestamp]
