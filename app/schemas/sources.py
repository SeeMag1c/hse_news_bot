import os
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

from app.database.models import SourceType

ALLOWED_CATEGORIES = {
    "politics", "economy", "technology", "science", "business", "sports",
    "culture", "society", "other", "uncategorized",
}
SENSITIVE_PARTS = ("key", "token", "secret", "password", "authorization")


def validate_no_plain_secrets(value: Any, path: str = "settings") -> Any:
    if isinstance(value, dict):
        for key, item in value.items():
            is_auth_value = path.lower().endswith(".auth") and key.lower() == "value"
            if (is_auth_value or any(part in key.lower() for part in SENSITIVE_PARTS)) and item is not None:
                if not isinstance(item, str) or not item.startswith("env:"):
                    raise ValueError(f"{path}.{key} must use an env:VARIABLE reference")
            validate_no_plain_secrets(item, f"{path}.{key}")
    elif isinstance(value, list):
        for item in value:
            validate_no_plain_secrets(item, path)
    return value


def resolve_env_refs(value: Any) -> Any:
    if isinstance(value, str) and value.startswith("env:"):
        name = value[4:]
        if not name or name not in os.environ:
            raise ValueError(f"Referenced environment variable is unavailable: {name}")
        return os.environ[name]
    if isinstance(value, dict):
        return {key: resolve_env_refs(item) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_env_refs(item) for item in value]
    return value


class SourceBase(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    url: HttpUrl
    type: SourceType
    language: str | None = Field(default=None, max_length=16)
    category: str | None = None
    is_active: bool = True
    check_interval_minutes: int = Field(default=10, ge=1, le=10080)
    settings: dict[str, Any] = Field(default_factory=dict)

    @field_validator("category")
    @classmethod
    def category_allowed(cls, value: str | None) -> str | None:
        if value is not None and value not in ALLOWED_CATEGORIES:
            raise ValueError("unknown category")
        return value

    @field_validator("settings")
    @classmethod
    def secrets_are_references(cls, value: dict[str, Any]) -> dict[str, Any]:
        return validate_no_plain_secrets(value)


class SourceCreate(SourceBase):
    pass


class SourceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    url: HttpUrl | None = None
    type: SourceType | None = None
    language: str | None = Field(default=None, max_length=16)
    category: str | None = None
    is_active: bool | None = None
    check_interval_minutes: int | None = Field(default=None, ge=1, le=10080)
    settings: dict[str, Any] | None = None

    @model_validator(mode="after")
    def validate_fields(self):
        for field in ("name", "url", "type", "is_active", "check_interval_minutes", "settings"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        if self.category is not None and self.category not in ALLOWED_CATEGORIES:
            raise ValueError("unknown category")
        if self.settings is not None:
            validate_no_plain_secrets(self.settings)
        return self


class SourceRead(SourceBase):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    last_checked_at: datetime | None
    last_success_at: datetime | None
    consecutive_errors: int
    etag: str | None
    last_modified: str | None
    created_at: datetime
    updated_at: datetime


class CollectionAccepted(BaseModel):
    operation_id: uuid.UUID
    status: str = "queued"

