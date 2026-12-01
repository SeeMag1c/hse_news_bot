import uuid
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

from app.database.models import ArticleStatus


class NewsArticle(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    source_id: uuid.UUID
    external_id: str | None = None
    title: str = Field(min_length=1, max_length=1000)
    url: HttpUrl
    canonical_url: HttpUrl
    description: str | None = None
    content: str | None = None
    author: str | None = Field(default=None, max_length=500)
    published_at: datetime | None = None
    collected_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    language: str | None = Field(default=None, max_length=16)
    category: str | None = Field(default=None, max_length=32)
    image_url: HttpUrl | None = None
    content_hash: str = Field(min_length=64, max_length=64)
    status: ArticleStatus = ArticleStatus.new

    @field_validator("published_at", "collected_at")
    @classmethod
    def utc_dates(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class RawArticle(BaseModel):
    external_id: str | None = None
    title: str
    url: str
    canonical_url: str | None = None
    description: str | None = None
    content: str | None = None
    author: str | None = None
    published_at: datetime | str | None = None
    language: str | None = None
    category: str | None = None
    image_url: str | None = None


class ArticleRead(NewsArticle):
    pass


class ArticlePage(BaseModel):
    items: list[ArticleRead]
    total: int
    limit: int
    offset: int

