from functools import lru_cache

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    environment: str = "development"
    database_url: str = Field(
        default="postgresql+asyncpg://news:news@localhost:5432/news", repr=False
    )
    database_host: str = "localhost"
    database_port: int = Field(default=5432, ge=1, le=65535)
    postgres_db: str = "news"
    postgres_user: str = "news"
    postgres_password: SecretStr | None = None

    @model_validator(mode="after")
    def database_from_components(self):
        if (
            self.environment == "production"
            and self.database_url == "postgresql+asyncpg://news:news@localhost:5432/news"
        ):
            raise ValueError("Задайте DATABASE_URL или пустое значение и компоненты подключения.")
        if not self.database_url:
            if not self.postgres_password:
                raise ValueError("POSTGRES_PASSWORD is required")
            self.database_url = URL.create(
                "postgresql+asyncpg",
                username=self.postgres_user,
                password=self.postgres_password.get_secret_value(),
                host=self.database_host,
                port=self.database_port,
                database=self.postgres_db,
            ).render_as_string(hide_password=False)
        return self

    api_key: SecretStr | None = None
    telegram_bot_token: SecretStr | None = None
    admin_cookie_secure: bool = True
    http_timeout_seconds: float = Field(default=20, gt=0)
    http_max_connections: int = Field(default=20, ge=1)
    http_max_redirects: int = Field(default=5, ge=0)
    http_max_response_bytes: int = Field(default=10 * 1024 * 1024, ge=1)
    http_retries: int = Field(default=3, ge=0, le=10)
    scheduler_sync_seconds: int = 30
    manual_poll_seconds: int = 3
    log_level: str = "INFO"
    user_agent: str = "HseNewsCollector/1.0 (+https://example.invalid/bot)"
    secret_env_prefix: str = Field(default="NEWS_SECRET_")

    @field_validator("admin_cookie_secure")
    @classmethod
    def secure_admin_cookie(cls, value: bool, info):
        if info.data.get("environment") == "production" and not value:
            raise ValueError("В production административные cookie требуют HTTPS.")
        return value

    @field_validator("api_key")
    @classmethod
    def production_key(cls, value: SecretStr | None, info):
        environment = info.data.get("environment", "development")
        if environment == "production" and (value is None or not value.get_secret_value()):
            raise ValueError("API_KEY is required in production")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
