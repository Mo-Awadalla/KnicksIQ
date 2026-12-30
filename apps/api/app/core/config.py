"""Application configuration loaded from environment variables."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings.

    When `test_mode` is True, the DB URL is forced to an in-memory
    SQLite database so unit/integration tests can run without a
    Postgres instance.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: str = Field(default="development")
    debug: bool = False
    test_mode: bool = False

    db_url: str = "postgresql+asyncpg://knicksiq:knicksiq@localhost:5432/knicksiq"
    db_echo: bool = False
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_pool_timeout_seconds: float = 5.0
    db_statement_timeout_ms: int = 3000
    seed_on_startup: bool = False

    log_level: str = "INFO"
    log_json: bool = True

    redis_url: str | None = None

    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    trusted_hosts: list[str] = Field(
        default_factory=lambda: ["localhost", "127.0.0.1", "testserver", "test"]
    )
    public_web_origin: str = "http://localhost:5173"
    ip_hash_secret: str = "development-only-change-me"

    ai_provider: str = "mock"
    ai_base_url: str = "https://api.openai.com/v1"
    ai_api_key: str | None = None
    ai_chat_model: str = "deepseek/deepseek-v4.1-flash"
    ai_request_timeout_seconds: float = 20.0
    ai_reasoning_effort: Literal["none", "minimal", "low", "medium", "high"] | None = None

    openrouter_api_key: str | None = None
    analyst_deadline_seconds: float = Field(default=30, gt=0, le=30)
    analyst_max_model_calls: int = Field(default=6, ge=2, le=6)
    analyst_call_reservation_usd: float = Field(default=0.01, gt=0)

    public_chat_rate_limit_per_minute: int = 10
    public_chat_rate_limit_per_day: int = 100
    require_active_release: bool = True
    sentry_dsn: str | None = None
    openrouter_monthly_cutoff_usd: float = 8.0
    openrouter_allowed_models: list[str] = Field(default_factory=list)

    @property
    def effective_db_url(self) -> str:
        if self.test_mode:
            return "sqlite+aiosqlite:///:memory:"
        url = self.db_url
        if url.startswith("postgresql://"):
            url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
        if url.startswith("postgresql+asyncpg://"):
            parts = urlsplit(url)
            query = [
                ("ssl" if key == "sslmode" else key, value)
                for key, value in parse_qsl(parts.query, keep_blank_values=True)
                if key != "channel_binding"
            ]
            url = urlunsplit(
                (parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)
            )
        return url

    @property
    def is_production(self) -> bool:
        return self.environment.lower() == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
