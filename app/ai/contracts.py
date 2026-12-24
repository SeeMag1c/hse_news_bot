from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class Task(StrEnum):
    classification = "classification"
    summary = "summary"
    duplicates = "duplicates"
    relevance = "relevance"


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timeout: float = Field(default=30, gt=0, le=300)
    retries: int = Field(default=2, ge=0, le=5)
    concurrency: int = Field(default=2, ge=1, le=50)
    requests_per_minute: int = Field(default=20, ge=1)
    requests_per_day: int = Field(default=1000, ge=1)
    output_mode: str = Field(default="text", pattern="^(text|json_object|json_schema)$")
    token_parameter: str = Field(
        default="max_tokens", pattern="^(max_tokens|max_completion_tokens|omit)$"
    )
    max_output_tokens: int = Field(default=1024, ge=1, le=16384)
    temperature: float | None = Field(default=None, ge=0, le=2)


class PublicNews(BaseModel):
    """Only public article fields; never pass user profiles or Telegram identifiers."""

    model_config = ConfigDict(extra="forbid")
    title: str = Field(max_length=1000)
    text: str = Field(max_length=100000)
    candidate_text: str | None = Field(default=None, max_length=100000)
    categories: list[str] = Field(default_factory=list, max_length=100)
    topic: str | None = Field(default=None, max_length=1000)


class Classification(BaseModel):
    categories: list[str]


class Summary(BaseModel):
    summary: str = Field(min_length=1)


class Duplicates(BaseModel):
    duplicate: bool


class Relevance(BaseModel):
    score: float = Field(ge=0, le=1)


RESULTS = {
    Task.classification: Classification,
    Task.summary: Summary,
    Task.duplicates: Duplicates,
    Task.relevance: Relevance,
}


class AIError(Exception):
    def __init__(self, code: str, *, retryable: bool = False, retry_after: int | None = None):
        self.retry_after = retry_after
        self.code, self.retryable = code, retryable
        super().__init__(code)
