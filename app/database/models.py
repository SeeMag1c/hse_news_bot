import enum
import uuid
from datetime import datetime, time
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class SourceType(enum.StrEnum):
    rss = "rss"
    api = "api"
    html = "html"


class ArticleStatus(enum.StrEnum):
    new = "new"
    processed = "processed"
    rejected = "rejected"


class LogStatus(enum.StrEnum):
    queued = "queued"
    running = "running"
    success = "success"
    partial = "partial"
    failed = "failed"


class NewsSource(Base):
    __tablename__ = "news_sources"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(Text)
    type: Mapped[SourceType] = mapped_column(Enum(SourceType, name="source_type"))
    language: Mapped[str | None] = mapped_column(String(16))
    category: Mapped[str | None] = mapped_column(String(32))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    check_interval_minutes: Mapped[int] = mapped_column(Integer, default=10, server_default="10")
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consecutive_errors: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    etag: Mapped[str | None] = mapped_column(String(512))
    last_modified: Mapped[str | None] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    articles: Mapped[list["NewsArticle"]] = relationship(back_populates="source")

    __table_args__ = (CheckConstraint("check_interval_minutes > 0"),)

    def configure_feed(self, url: str, source_type: SourceType) -> None:
        if (self.url, self.type) != (url, source_type):
            self.url, self.type = url, source_type
            self.etag = self.last_modified = self.last_checked_at = None


class NewsArticle(Base):
    __tablename__ = "news_articles"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("news_sources.id", ondelete="CASCADE"), nullable=False
    )
    external_id: Mapped[str | None] = mapped_column(String(1024))
    title: Mapped[str] = mapped_column(String(1000))
    url: Mapped[str] = mapped_column(Text)
    canonical_url: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    content: Mapped[str | None] = mapped_column(Text)
    author: Mapped[str | None] = mapped_column(String(500))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    collected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    language: Mapped[str | None] = mapped_column(String(16))
    category: Mapped[str | None] = mapped_column(String(32))
    image_url: Mapped[str | None] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[ArticleStatus] = mapped_column(
        Enum(ArticleStatus, name="article_status"), default=ArticleStatus.new
    )
    source: Mapped[NewsSource] = relationship(back_populates="articles")
    group_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("news_groups.id", ondelete="SET NULL"), index=True
    )
    summary: Mapped[str | None] = mapped_column(Text)
    is_excluded: Mapped[bool] = mapped_column(Boolean, server_default="false")

    __table_args__ = (
        UniqueConstraint("canonical_url", name="uq_articles_canonical_url"),
        UniqueConstraint("source_id", "content_hash", name="uq_articles_source_hash"),
        Index(
            "uq_articles_source_external_id",
            "source_id",
            "external_id",
            unique=True,
            postgresql_where=(external_id.is_not(None)),
        ),
        Index("ix_articles_source_id", "source_id"),
        Index("ix_articles_published_at", "published_at"),
        Index("ix_articles_collected_at", "collected_at"),
        Index("ix_articles_category", "category"),
        Index("ix_articles_language", "language"),
        Index("ix_articles_status", "status"),
    )


class CollectionLog(Base):
    __tablename__ = "collection_logs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("news_sources.id", ondelete="CASCADE"), index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[LogStatus] = mapped_column(Enum(LogStatus, name="log_status"))
    fetched_count: Mapped[int] = mapped_column(Integer, default=0)
    inserted_count: Mapped[int] = mapped_column(Integer, default=0)
    duplicate_count: Mapped[int] = mapped_column(Integer, default=0)
    error_count: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Entity:
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class User(Entity, Base):
    __tablename__ = "users"
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true")


class Category(Entity, Base):
    __tablename__ = "categories"
    code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    sort_order: Mapped[int] = mapped_column(Integer, server_default="0")
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true")


class UserCategory(Base):
    __tablename__ = "user_categories"
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    category_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("categories.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class UserSettings(Entity, Base):
    __tablename__ = "user_settings"
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True
    )
    timezone: Mapped[str] = mapped_column(String(64), server_default="Europe/Moscow")
    delivery_enabled: Mapped[bool] = mapped_column(Boolean, server_default="true")
    onboarding_complete: Mapped[bool] = mapped_column(Boolean, server_default="false")
    last_news_request_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivery_enabled_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserSchedule(Entity, Base):
    __tablename__ = "user_schedules"
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    local_time: Mapped[time] = mapped_column(Time)
    timezone: Mapped[str] = mapped_column(String(64), server_default="Europe/Moscow")
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    weekdays: Mapped[int] = mapped_column(Integer, server_default="127")
    __table_args__ = (UniqueConstraint("user_id", "local_time", "timezone"), CheckConstraint("weekdays BETWEEN 1 AND 127", name="ck_schedule_weekdays"))


class NewsCategory(Base):
    __tablename__ = "news_categories"
    article_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("news_articles.id", ondelete="CASCADE"), primary_key=True
    )
    category_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("categories.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class NewsGroup(Entity, Base):
    __tablename__ = "news_groups"
    event_key: Mapped[str] = mapped_column(String(255), unique=True)
    title: Mapped[str] = mapped_column(Text)


class DeliveryJob(Entity, Base):
    __tablename__ = "delivery_jobs"
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    schedule_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("user_schedules.id", ondelete="SET NULL")
    )
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), server_default="queued")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    automatic: Mapped[bool] = mapped_column(Boolean, server_default="false")
    __table_args__ = (
        UniqueConstraint("schedule_id", "scheduled_at"),
        CheckConstraint("attempts >= 0"),
        CheckConstraint("status IN ('queued','running','sent','failed','cancelled')"),
        Index("ix_delivery_due", "status", "next_attempt_at", "lease_until"),
        Index("uq_delivery_automatic_slot", "user_id", "scheduled_at", unique=True, postgresql_where=automatic),
    )


class DeliveryHistory(Entity, Base):
    __tablename__ = "delivery_history"
    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("delivery_jobs.id", ondelete="CASCADE"), index=True
    )
    article_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("news_articles.id", ondelete="SET NULL"), index=True
    )
    publication_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    event_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    status: Mapped[str] = mapped_column(String(16), server_default="queued")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger)
    __table_args__ = (
        UniqueConstraint("job_id", "publication_id"),
        CheckConstraint("attempts >= 0"),
        CheckConstraint("status IN ('queued','sent','failed')"),
    )


class AIConfiguration(Entity, Base):
    __tablename__ = "ai_configurations"
    name: Mapped[str] = mapped_column(String(128), unique=True)
    base_url: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(String(128))
    secret_ref: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    __table_args__ = (CheckConstraint("secret_ref ~ '^env:[A-Z][A-Z0-9_]*$'"),)


class AIPrompt(Entity, Base):
    __tablename__ = "ai_prompts"
    name: Mapped[str] = mapped_column(String(128))
    version: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    __table_args__ = (UniqueConstraint("name", "version"), CheckConstraint("version > 0"))


class SystemSetting(Entity, Base):
    __tablename__ = "system_settings"
    key: Mapped[str] = mapped_column(String(128), unique=True)
    value: Mapped[Any] = mapped_column(JSONB)


class TaskLog(Entity, Base):
    __tablename__ = "task_logs"
    task_type: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(16), server_default="queued")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    error_code: Mapped[str | None] = mapped_column(String(64))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint("attempts >= 0"),
        CheckConstraint("status IN ('queued','running','success','failed')"),
    )


class Admin(Entity, Base):
    __tablename__ = "admins"
    login: Mapped[str] = mapped_column(String(128), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true")


class AuditLog(Entity, Base):
    __tablename__ = "audit_logs"
    admin_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("admins.id", ondelete="SET NULL"), index=True
    )
    action: Mapped[str] = mapped_column(String(128), index=True)
    target_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class AdminSession(Base):
    __tablename__ = "admin_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    admin_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("admins.id", ondelete="CASCADE"))
    csrf_token: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class LoginThrottle(Base):
    __tablename__ = "admin_login_throttle"
    fingerprint: Mapped[str] = mapped_column(String(64), primary_key=True)
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AIProfile(Base):
    __tablename__ = "ai_profiles"
    task: Mapped[str] = mapped_column(String(32), primary_key=True)
    configuration_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_configurations.id"))
    encrypted_key: Mapped[str | None] = mapped_column(Text)
    options: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    __table_args__ = (CheckConstraint("task IN ('classification','summary','duplicates','relevance')"),)


class AIRequest(Entity, Base):
    __tablename__ = "ai_requests"
    task: Mapped[str] = mapped_column(ForeignKey("ai_profiles.task"), index=True)
    model: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(32))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    total_tokens: Mapped[int | None] = mapped_column(Integer)
    diagnostics: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class ArticleProcessing(Entity, Base):
    __tablename__ = "article_processing"
    article_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("news_articles.id", ondelete="CASCADE"), unique=True)
    state: Mapped[str] = mapped_column(String(16), server_default="queued")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    duplicate_of: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("news_articles.id", ondelete="SET NULL"))
    __table_args__ = (CheckConstraint("attempts >= 0"), CheckConstraint("state IN ('queued','running','failed','success','rejected')"), Index("ix_processing_due", "state", "next_attempt_at", "lease_until"))
