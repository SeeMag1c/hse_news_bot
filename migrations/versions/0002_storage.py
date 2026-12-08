"""Storage schema; preserves the existing 0001 collector migration."""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        "\nCREATE TABLE admins (\n\tlogin VARCHAR(128) NOT NULL, \n\tpassword_hash TEXT NOT NULL, \n\tis_active BOOLEAN DEFAULT 'true' NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (login)\n)\n\n"
    )
    op.execute(
        "\nCREATE TABLE ai_configurations (\n\tname VARCHAR(128) NOT NULL, \n\tbase_url TEXT NOT NULL, \n\tmodel VARCHAR(128) NOT NULL, \n\tsecret_ref VARCHAR(255) NOT NULL, \n\tis_active BOOLEAN DEFAULT 'true' NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tCHECK (secret_ref ~ '^env:[A-Z][A-Z0-9_]*$'), \n\tUNIQUE (name)\n)\n\n"
    )
    op.execute(
        "\nCREATE TABLE ai_prompts (\n\tname VARCHAR(128) NOT NULL, \n\tversion INTEGER NOT NULL, \n\tcontent TEXT NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (name, version), \n\tCHECK (version > 0)\n)\n\n"
    )
    op.execute(
        "\nCREATE TABLE categories (\n\tcode VARCHAR(64) NOT NULL, \n\tname VARCHAR(255) NOT NULL, \n\tis_active BOOLEAN DEFAULT 'true' NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (code)\n)\n\n"
    )
    op.execute(
        "\nCREATE TABLE news_groups (\n\tevent_key VARCHAR(255) NOT NULL, \n\ttitle TEXT NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (event_key)\n)\n\n"
    )
    op.execute(
        "\nCREATE TABLE system_settings (\n\tkey VARCHAR(128) NOT NULL, \n\tvalue JSONB NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (key)\n)\n\n"
    )
    op.execute(
        "\nCREATE TABLE task_logs (\n\ttask_type VARCHAR(64) NOT NULL, \n\tstatus VARCHAR(16) DEFAULT 'queued' NOT NULL, \n\tattempts INTEGER DEFAULT '0' NOT NULL, \n\terror_code VARCHAR(64), \n\tfinished_at TIMESTAMP WITH TIME ZONE, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tCHECK (attempts >= 0), \n\tCHECK (status IN ('queued','running','success','failed'))\n)\n\n"
    )
    op.execute(
        "\nCREATE TABLE users (\n\ttelegram_id BIGINT NOT NULL, \n\tis_active BOOLEAN DEFAULT 'true' NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (telegram_id)\n)\n\n"
    )
    op.execute(
        "\nCREATE TABLE audit_logs (\n\tadmin_id UUID, \n\taction VARCHAR(128) NOT NULL, \n\ttarget_id UUID, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(admin_id) REFERENCES admins (id) ON DELETE SET NULL\n)\n\n"
    )
    op.execute(
        "\nCREATE TABLE user_categories (\n\tuser_id UUID NOT NULL, \n\tcategory_id UUID NOT NULL, \n\tPRIMARY KEY (user_id, category_id), \n\tFOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE, \n\tFOREIGN KEY(category_id) REFERENCES categories (id) ON DELETE CASCADE\n)\n\n"
    )
    op.execute(
        "\nCREATE TABLE user_schedules (\n\tuser_id UUID NOT NULL, \n\tlocal_time TIME WITHOUT TIME ZONE NOT NULL, \n\ttimezone VARCHAR(64) DEFAULT 'Europe/Moscow' NOT NULL, \n\tis_active BOOLEAN DEFAULT 'true' NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (user_id, local_time, timezone), \n\tFOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE\n)\n\n"
    )
    op.execute(
        "\nCREATE TABLE user_settings (\n\tuser_id UUID NOT NULL, \n\ttimezone VARCHAR(64) DEFAULT 'Europe/Moscow' NOT NULL, \n\tdelivery_enabled BOOLEAN DEFAULT 'true' NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (user_id), \n\tFOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE\n)\n\n"
    )
    op.execute(
        "\nCREATE TABLE delivery_jobs (\n\tuser_id UUID NOT NULL, \n\tschedule_id UUID, \n\tscheduled_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tstatus VARCHAR(16) DEFAULT 'queued' NOT NULL, \n\tattempts INTEGER DEFAULT '0' NOT NULL, \n\tnext_attempt_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tlease_until TIMESTAMP WITH TIME ZONE, \n\tlease_token UUID, \n\terror_code VARCHAR(64), \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (schedule_id, scheduled_at), \n\tCHECK (attempts >= 0), \n\tCHECK (status IN ('queued','running','sent','failed','cancelled')), \n\tFOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE, \n\tFOREIGN KEY(schedule_id) REFERENCES user_schedules (id) ON DELETE SET NULL\n)\n\n"
    )
    op.execute(
        "\nCREATE TABLE news_categories (\n\tarticle_id UUID NOT NULL, \n\tcategory_id UUID NOT NULL, \n\tPRIMARY KEY (article_id, category_id), \n\tFOREIGN KEY(article_id) REFERENCES news_articles (id) ON DELETE CASCADE, \n\tFOREIGN KEY(category_id) REFERENCES categories (id) ON DELETE CASCADE\n)\n\n"
    )
    op.execute(
        "\nCREATE TABLE delivery_history (\n\tjob_id UUID NOT NULL, \n\tarticle_id UUID, \n\tpublication_id UUID NOT NULL, \n\tstatus VARCHAR(16) DEFAULT 'queued' NOT NULL, \n\tattempts INTEGER DEFAULT '0' NOT NULL, \n\tdelivered_at TIMESTAMP WITH TIME ZONE, \n\ttelegram_message_id BIGINT, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (job_id, publication_id), \n\tCHECK (attempts >= 0), \n\tCHECK (status IN ('queued','sent','failed')), \n\tFOREIGN KEY(job_id) REFERENCES delivery_jobs (id) ON DELETE CASCADE, \n\tFOREIGN KEY(article_id) REFERENCES news_articles (id) ON DELETE SET NULL\n)\n\n"
    )
    op.execute("CREATE INDEX ix_task_logs_task_type ON task_logs (task_type)")
    op.execute("CREATE INDEX ix_audit_logs_action ON audit_logs (action)")
    op.execute("CREATE INDEX ix_audit_logs_admin_id ON audit_logs (admin_id)")
    op.execute("CREATE INDEX ix_user_categories_category_id ON user_categories (category_id)")
    op.execute("CREATE INDEX ix_user_schedules_user_id ON user_schedules (user_id)")
    op.execute(
        "CREATE INDEX ix_delivery_due ON delivery_jobs (status, next_attempt_at, lease_until)"
    )
    op.execute("CREATE INDEX ix_delivery_jobs_user_id ON delivery_jobs (user_id)")
    op.execute("CREATE INDEX ix_news_categories_category_id ON news_categories (category_id)")
    op.execute("CREATE INDEX ix_delivery_history_job_id ON delivery_history (job_id)")
    op.execute("CREATE INDEX ix_delivery_history_article_id ON delivery_history (article_id)")
    op.execute(
        "ALTER TABLE news_articles ADD COLUMN group_id UUID REFERENCES news_groups(id) ON DELETE SET NULL"
    )
    op.execute("ALTER TABLE news_articles ADD COLUMN summary TEXT")
    op.execute("CREATE INDEX ix_news_articles_group_id ON news_articles(group_id)")


def downgrade():
    op.drop_column("news_articles", "summary")
    op.drop_column("news_articles", "group_id")
    op.drop_table("delivery_history")
    op.drop_table("news_categories")
    op.drop_table("delivery_jobs")
    op.drop_table("user_settings")
    op.drop_table("user_schedules")
    op.drop_table("user_categories")
    op.drop_table("audit_logs")
    op.drop_table("users")
    op.drop_table("task_logs")
    op.drop_table("system_settings")
    op.drop_table("news_groups")
    op.drop_table("categories")
    op.drop_table("ai_prompts")
    op.drop_table("ai_configurations")
    op.drop_table("admins")
