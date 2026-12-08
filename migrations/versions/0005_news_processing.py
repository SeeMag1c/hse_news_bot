"""Durable news processing queue."""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        "\nCREATE TABLE article_processing (\n\tarticle_id UUID NOT NULL, \n\tstate VARCHAR(16) DEFAULT 'queued' NOT NULL, \n\tattempts INTEGER DEFAULT '0' NOT NULL, \n\tnext_attempt_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tlease_until TIMESTAMP WITH TIME ZONE, \n\terror_code VARCHAR(64), \n\tduplicate_of UUID, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tCHECK (attempts >= 0), \n\tCHECK (state IN ('queued','running','failed','success','rejected')), \n\tUNIQUE (article_id), \n\tFOREIGN KEY(article_id) REFERENCES news_articles (id) ON DELETE CASCADE, \n\tFOREIGN KEY(duplicate_of) REFERENCES news_articles (id) ON DELETE SET NULL\n)\n\n"
    )
    op.execute(
        "CREATE INDEX ix_processing_due ON article_processing (state, next_attempt_at, lease_until)"
    )


def downgrade():
    op.drop_table("article_processing")
