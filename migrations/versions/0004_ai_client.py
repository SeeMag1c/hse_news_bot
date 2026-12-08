"""AI profiles and request metadata."""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        "\nCREATE TABLE ai_profiles (\n\ttask VARCHAR(32) NOT NULL, \n\tconfiguration_id UUID NOT NULL, \n\tencrypted_key TEXT, \n\toptions JSONB DEFAULT '{}' NOT NULL, \n\tPRIMARY KEY (task), \n\tCHECK (task IN ('classification','summary','duplicates','relevance')), \n\tFOREIGN KEY(configuration_id) REFERENCES ai_configurations (id)\n)\n\n"
    )
    op.execute(
        "\nCREATE TABLE ai_requests (\n\ttask VARCHAR(32) NOT NULL, \n\tmodel VARCHAR(128) NOT NULL, \n\tstatus VARCHAR(32) NOT NULL, \n\tduration_ms INTEGER, \n\tprompt_tokens INTEGER, \n\tcompletion_tokens INTEGER, \n\ttotal_tokens INTEGER, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(task) REFERENCES ai_profiles (task)\n)\n\n"
    )
    op.execute("CREATE INDEX ix_ai_requests_task ON ai_requests (task)")


def downgrade():
    op.drop_table("ai_requests")
    op.drop_table("ai_profiles")
