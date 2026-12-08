"""Admin sessions, login throttling and category ordering."""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "categories", sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0")
    )
    op.execute(
        "\nCREATE TABLE admin_sessions (\n\ttoken_hash VARCHAR(64) NOT NULL, \n\tadmin_id UUID, \n\tcsrf_token VARCHAR(64) NOT NULL, \n\texpires_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (token_hash), \n\tFOREIGN KEY(admin_id) REFERENCES admins (id) ON DELETE CASCADE\n)\n\n"
    )
    op.execute("CREATE INDEX ix_admin_sessions_expires_at ON admin_sessions (expires_at)")
    op.execute(
        "\nCREATE TABLE admin_login_throttle (\n\tfingerprint VARCHAR(64) NOT NULL, \n\tattempts INTEGER DEFAULT '0' NOT NULL, \n\texpires_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (fingerprint)\n)\n\n"
    )


def downgrade():
    op.drop_table("admin_login_throttle")
    op.drop_table("admin_sessions")
    op.drop_column("categories", "sort_order")
