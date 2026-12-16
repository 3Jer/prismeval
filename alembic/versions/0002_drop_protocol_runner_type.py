"""Remove retired runs and narrow the runner CHECK. Downgrade restores only the CHECK."""

from __future__ import annotations

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def _replace_check(condition: str) -> None:
    name = op.f("ck_eval_runs_runner_type")
    op.drop_constraint(name, "eval_runs", type_="check")
    op.create_check_constraint(name, "eval_runs", condition)


def upgrade() -> None:
    op.execute("DELETE FROM eval_runs WHERE runner_type = 'protocol'")
    _replace_check("runner_type IN ('mock', 'harbor')")


def downgrade() -> None:
    _replace_check("runner_type IN ('mock', 'harbor', 'protocol')")
