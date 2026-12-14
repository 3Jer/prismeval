"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-12-10 16:43:09.834794
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    op.create_table(
        "datasets",
        sa.Column("id", sa.Uuid(as_uuid=True, native_uuid=False), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False),
        sa.Column("description", mysql.MEDIUMTEXT(), nullable=True),
        sa.Column(
            "metadata",
            sa.JSON(),
            server_default=sa.text("(JSON_OBJECT())"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_datasets")),
        sa.UniqueConstraint("name", "version", name=op.f("uq_datasets_name_version")),
    )
    op.create_table(
        "cases",
        sa.Column("id", sa.Uuid(as_uuid=True, native_uuid=False), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True, native_uuid=False), nullable=False),
        sa.Column("external_id", sa.String(length=128), nullable=False),
        sa.Column("title", sa.String(length=256), nullable=False),
        sa.Column("prompt", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column(
            "input_payload",
            sa.JSON(),
            server_default=sa.text("(JSON_OBJECT())"),
            nullable=False,
        ),
        sa.Column(
            "grader_config",
            sa.JSON(),
            server_default=sa.text("(JSON_OBJECT())"),
            nullable=False,
        ),
        sa.Column(
            "tags",
            sa.JSON(),
            server_default=sa.text("(JSON_ARRAY())"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["datasets.id"],
            name=op.f("fk_cases_dataset_id_datasets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cases")),
        sa.UniqueConstraint(
            "dataset_id", "external_id", name=op.f("uq_cases_dataset_id_external_id")
        ),
    )
    op.create_index(op.f("ix_cases_dataset_id"), "cases", ["dataset_id"], unique=False)
    op.create_table(
        "eval_runs",
        sa.Column("id", sa.Uuid(as_uuid=True, native_uuid=False), nullable=False),
        sa.Column("name", sa.String(length=256), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True, native_uuid=False), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "running",
                "completed",
                "failed",
                "cancelled",
                name=op.f("ck_eval_runs_eval_run_status"),
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            server_default="pending",
            nullable=False,
        ),
        sa.Column(
            "runner_type",
            sa.Enum(
                "mock",
                "harbor",
                "protocol",
                name=op.f("ck_eval_runs_runner_type"),
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("agent_name", sa.String(length=128), nullable=False),
        sa.Column("agent_version", sa.String(length=64), nullable=False),
        sa.Column(
            "agent_config",
            sa.JSON(),
            server_default=sa.text("(JSON_OBJECT())"),
            nullable=False,
        ),
        sa.Column("k", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default=sa.text("3"), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), server_default=sa.text("300"), nullable=False),
        sa.Column("total_trials", sa.Integer(), nullable=False),
        sa.Column(
            "metadata",
            sa.JSON(),
            server_default=sa.text("(JSON_OBJECT())"),
            nullable=False,
        ),
        sa.Column("started_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("completed_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.CheckConstraint("k >= 1", name=op.f("ck_eval_runs_k_positive")),
        sa.CheckConstraint("max_attempts >= 1", name=op.f("ck_eval_runs_max_attempts_positive")),
        sa.CheckConstraint(
            "timeout_seconds >= 1", name=op.f("ck_eval_runs_timeout_seconds_positive")
        ),
        sa.CheckConstraint("total_trials >= 1", name=op.f("ck_eval_runs_total_trials_positive")),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["datasets.id"],
            name=op.f("fk_eval_runs_dataset_id_datasets"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_eval_runs")),
    )
    op.create_index(op.f("ix_eval_runs_dataset_id"), "eval_runs", ["dataset_id"], unique=False)
    op.create_index(op.f("ix_eval_runs_status"), "eval_runs", ["status"], unique=False)
    op.create_table(
        "trials",
        sa.Column("id", sa.Uuid(as_uuid=True, native_uuid=False), nullable=False),
        sa.Column("run_id", sa.Uuid(as_uuid=True, native_uuid=False), nullable=False),
        sa.Column("case_id", sa.Uuid(as_uuid=True, native_uuid=False), nullable=False),
        sa.Column("sample_index", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "running",
                "grading",
                "succeeded",
                "failed",
                "timeout",
                "cancelled",
                name=op.f("ck_trials_trial_status"),
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("attempt", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default=sa.text("3"), nullable=False),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("last_heartbeat_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("artifact_prefix", sa.String(length=512), nullable=False),
        sa.Column("exit_code", sa.Integer(), nullable=True),
        sa.Column("error_type", sa.String(length=128), nullable=True),
        sa.Column("error_message", mysql.MEDIUMTEXT(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("cache_read_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "cost_usd",
            sa.Numeric(precision=12, scale=6),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("turn_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("started_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("finished_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.CheckConstraint("attempt >= 0", name=op.f("ck_trials_attempt_nonnegative")),
        sa.CheckConstraint("max_attempts >= 1", name=op.f("ck_trials_max_attempts_positive")),
        sa.CheckConstraint("sample_index >= 0", name=op.f("ck_trials_sample_index_nonnegative")),
        sa.ForeignKeyConstraint(
            ["case_id"], ["cases.id"], name=op.f("fk_trials_case_id_cases"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["eval_runs.id"],
            name=op.f("fk_trials_run_id_eval_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trials")),
        sa.UniqueConstraint(
            "run_id", "case_id", "sample_index", name=op.f("uq_trials_run_id_case_id_sample_index")
        ),
    )
    op.create_index(op.f("ix_trials_case_id"), "trials", ["case_id"], unique=False)
    op.create_index(
        "ix_trials_claim",
        "trials",
        ["status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_trials_lease_reaper",
        "trials",
        ["status", "lease_expires_at"],
        unique=False,
    )
    op.create_index(op.f("ix_trials_run_id"), "trials", ["run_id"], unique=False)
    op.create_table(
        "grade_results",
        sa.Column("id", sa.Uuid(as_uuid=True, native_uuid=False), nullable=False),
        sa.Column("trial_id", sa.Uuid(as_uuid=True, native_uuid=False), nullable=False),
        sa.Column("grader_name", sa.String(length=128), nullable=False),
        sa.Column(
            "dimension",
            sa.Enum(
                "outcome",
                "trajectory",
                "safety",
                "efficiency",
                name=op.f("ck_grade_results_grade_dimension"),
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("score", sa.Double(), nullable=False),
        sa.Column("failure_tag", sa.String(length=64), nullable=True),
        sa.Column("reason", mysql.MEDIUMTEXT(), nullable=True),
        sa.Column(
            "details",
            sa.JSON(),
            server_default=sa.text("(JSON_OBJECT())"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "score >= 0.0 AND score <= 1.0", name=op.f("ck_grade_results_score_range")
        ),
        sa.ForeignKeyConstraint(
            ["trial_id"],
            ["trials.id"],
            name=op.f("fk_grade_results_trial_id_trials"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_grade_results")),
        sa.UniqueConstraint(
            "trial_id",
            "grader_name",
            "dimension",
            name=op.f("uq_grade_results_trial_id_grader_name_dimension"),
        ),
    )
    op.create_index(op.f("ix_grade_results_trial_id"), "grade_results", ["trial_id"], unique=False)
    op.create_table(
        "trace_spans",
        sa.Column("id", sa.Uuid(as_uuid=True, native_uuid=False), nullable=False),
        sa.Column("trial_id", sa.Uuid(as_uuid=True, native_uuid=False), nullable=False),
        sa.Column("trace_id", sa.String(length=32), nullable=False),
        sa.Column("span_id", sa.String(length=16), nullable=False),
        sa.Column("parent_span_id", sa.String(length=16), nullable=True),
        sa.Column(
            "span_type",
            sa.Enum(
                "trial",
                "turn",
                "llm_call",
                "tool_call",
                "compact_event",
                "subagent",
                "verifier",
                name=op.f("ck_trace_spans_span_type"),
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=256), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "unset",
                "ok",
                "error",
                name=op.f("ck_trace_spans_span_status"),
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            server_default="unset",
            nullable=False,
        ),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column("tool_name", sa.String(length=128), nullable=True),
        sa.Column(
            "started_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.Column("ended_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("cache_read_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("cache_write_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "cost_usd",
            sa.Numeric(precision=12, scale=6),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "attributes",
            sa.JSON(),
            server_default=sa.text("(JSON_OBJECT())"),
            nullable=False,
        ),
        sa.Column("payload_ref", sa.String(length=512), nullable=True),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=6),
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["trial_id"],
            ["trials.id"],
            name=op.f("fk_trace_spans_trial_id_trials"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trace_spans")),
        sa.UniqueConstraint("trial_id", "span_id", name=op.f("uq_trace_spans_trial_id_span_id")),
    )
    op.create_index(op.f("ix_trace_spans_trace_id"), "trace_spans", ["trace_id"], unique=False)
    op.create_index(op.f("ix_trace_spans_trial_id"), "trace_spans", ["trial_id"], unique=False)
    op.create_index(
        "ix_trace_spans_trial_started", "trace_spans", ["trial_id", "started_at"], unique=False
    )


def downgrade() -> None:
    # MySQL drops the indexes with each table. Dropping them separately can
    # fail while InnoDB still needs them to enforce a foreign key.
    op.drop_table("trace_spans")
    op.drop_table("grade_results")
    op.drop_table("trials")
    op.drop_table("eval_runs")
    op.drop_table("cases")
    op.drop_table("datasets")
