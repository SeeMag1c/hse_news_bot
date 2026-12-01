"""Default collection interval; preserve explicitly configured intervals."""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("news_sources", "check_interval_minutes", server_default=sa.text("10"))


def downgrade() -> None:
    op.alter_column("news_sources", "check_interval_minutes", server_default=None)
