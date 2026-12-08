"""Allow exclusion of publications without losing their processing result."""
import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("news_articles", sa.Column("is_excluded", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column("news_articles", "is_excluded")
