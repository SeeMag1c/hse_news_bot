"""Initial news collector schema."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

source_type = postgresql.ENUM("rss", "api", "html", name="source_type", create_type=False)
article_status = postgresql.ENUM("new", "processed", "rejected", name="article_status", create_type=False)
log_status = postgresql.ENUM("queued", "running", "success", "partial", "failed", name="log_status", create_type=False)


def upgrade() -> None:
    bind = op.get_bind()
    source_type.create(bind, checkfirst=True)
    article_status.create(bind, checkfirst=True)
    log_status.create(bind, checkfirst=True)
    op.create_table("news_sources",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(255), nullable=False), sa.Column("url", sa.Text(), nullable=False),
        sa.Column("type", source_type, nullable=False), sa.Column("language", sa.String(16)),
        sa.Column("category", sa.String(32)), sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("check_interval_minutes", sa.Integer(), nullable=False),
        sa.Column("settings", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column("last_checked_at", sa.DateTime(timezone=True)), sa.Column("last_success_at", sa.DateTime(timezone=True)),
        sa.Column("consecutive_errors", sa.Integer(), server_default="0", nullable=False),
        sa.Column("etag", sa.String(512)), sa.Column("last_modified", sa.String(512)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("check_interval_minutes > 0"),
    )
    op.create_table("news_articles",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("news_sources.id", ondelete="CASCADE"), nullable=False),
        sa.Column("external_id", sa.String(1024)), sa.Column("title", sa.String(1000), nullable=False),
        sa.Column("url", sa.Text(), nullable=False), sa.Column("canonical_url", sa.Text(), nullable=False),
        sa.Column("description", sa.Text()), sa.Column("content", sa.Text()), sa.Column("author", sa.String(500)),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column("collected_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("language", sa.String(16)), sa.Column("category", sa.String(32)), sa.Column("image_url", sa.Text()),
        sa.Column("content_hash", sa.String(64), nullable=False), sa.Column("status", article_status, nullable=False),
        sa.UniqueConstraint("canonical_url", name="uq_articles_canonical_url"),
        sa.UniqueConstraint("source_id", "content_hash", name="uq_articles_source_hash"),
    )
    op.create_index("uq_articles_source_external_id", "news_articles", ["source_id", "external_id"], unique=True,
                    postgresql_where=sa.text("external_id IS NOT NULL"))
    for column in ("source_id", "published_at", "collected_at", "category", "language", "status"):
        op.create_index(f"ix_articles_{column}", "news_articles", [column])
    op.create_table("collection_logs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("news_sources.id", ondelete="CASCADE"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)), sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("status", log_status, nullable=False), sa.Column("fetched_count", sa.Integer(), nullable=False),
        sa.Column("inserted_count", sa.Integer(), nullable=False), sa.Column("duplicate_count", sa.Integer(), nullable=False),
        sa.Column("error_count", sa.Integer(), nullable=False), sa.Column("error_message", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_collection_logs_source_id", "collection_logs", ["source_id"])


def downgrade() -> None:
    op.drop_table("collection_logs")
    op.drop_table("news_articles")
    op.drop_table("news_sources")
    log_status.drop(op.get_bind(), checkfirst=True)
    article_status.drop(op.get_bind(), checkfirst=True)
    source_type.drop(op.get_bind(), checkfirst=True)

