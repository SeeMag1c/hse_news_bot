"""Weekdays and onboarding state on existing user models."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "user_settings",
        sa.Column("onboarding_complete", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.add_column(
        "user_schedules", sa.Column("weekdays", sa.Integer(), nullable=False, server_default="127")
    )
    op.create_check_constraint(
        "ck_schedule_weekdays", "user_schedules", "weekdays BETWEEN 1 AND 127"
    )


def downgrade() -> None:
    op.drop_constraint("ck_schedule_weekdays", "user_schedules", type_="check")
    op.drop_column("user_schedules", "weekdays")
    op.drop_column("user_settings", "onboarding_complete")
