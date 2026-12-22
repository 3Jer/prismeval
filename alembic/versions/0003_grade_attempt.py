"""Keep grades per attempt. Downgrade retains only the current attempt."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

_OLD = "uq_grade_results_trial_id_grader_name_dimension"
_NEW = "uq_grade_results_trial_id_attempt_grader_name_dimension"


def upgrade() -> None:
    op.add_column("grade_results", sa.Column("attempt", sa.Integer(), nullable=True))
    # Older rows have no attempt ID. Preserve pre-claim grades under zero
    # when their original attempt cannot be determined.
    op.execute("""
        UPDATE grade_results g JOIN trials t ON t.id = g.trial_id
        SET g.attempt = CASE WHEN g.created_at < t.started_at THEN 0 ELSE t.attempt END
    """)
    op.alter_column("grade_results", "attempt", existing_type=sa.Integer(), nullable=False)
    op.create_check_constraint(
        op.f("ck_grade_results_attempt_nonnegative"), "grade_results", "attempt >= 0"
    )
    op.create_unique_constraint(
        op.f(_NEW), "grade_results", ["trial_id", "attempt", "grader_name", "dimension"]
    )
    op.drop_constraint(op.f(_OLD), "grade_results", type_="unique")


def downgrade() -> None:
    op.execute("""
        DELETE g FROM grade_results g JOIN trials t ON t.id = g.trial_id
        WHERE g.attempt <> t.attempt
    """)
    op.create_unique_constraint(
        op.f(_OLD), "grade_results", ["trial_id", "grader_name", "dimension"]
    )
    op.drop_constraint(op.f(_NEW), "grade_results", type_="unique")
    op.drop_constraint(op.f("ck_grade_results_attempt_nonnegative"), "grade_results", type_="check")
    op.drop_column("grade_results", "attempt")
