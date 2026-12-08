"""Persist automatic slots and event delivery receipts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user_settings", sa.Column("delivery_enabled_since", sa.DateTime(timezone=True)))
    op.add_column(
        "delivery_jobs",
        sa.Column("automatic", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index(
        "uq_delivery_automatic_slot",
        "delivery_jobs",
        ["user_id", "scheduled_at"],
        unique=True,
        postgresql_where=sa.text("automatic"),
    )
    op.add_column("delivery_history", sa.Column("event_id", UUID()))


def downgrade() -> None:
    op.drop_column("delivery_history", "event_id")
    op.drop_index("uq_delivery_automatic_slot", table_name="delivery_jobs")
    op.drop_column("delivery_jobs", "automatic")
    op.drop_column("user_settings", "delivery_enabled_since")
