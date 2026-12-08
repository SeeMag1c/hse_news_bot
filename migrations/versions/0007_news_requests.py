"""Coordinate manual request throttling across processes."""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user_settings", sa.Column("last_news_request_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("user_settings", "last_news_request_at")
