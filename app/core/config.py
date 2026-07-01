"""
Application settings loaded from environment variables.

All credentials come from the environment — never hardcoded.
Use .env for local development; inject via secrets manager in production.
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import List

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Database ──────────────────────────────────────────────────────────────
    # asyncpg URL for FastAPI.  Alembic derives its sync URL from this.
    # Format: postgresql+asyncpg://user:pass@host:port/db
    database_url: str = Field(..., description="PostgreSQL connection URL (asyncpg)")

    # ── JWT ───────────────────────────────────────────────────────────────────
    # Shared secret between this service and the external token issuer.
    # Must be at least 32 cryptographically random bytes (256 bits).
    # Generate: python -c "import secrets; print(secrets.token_hex(32))"
    jwt_secret: str = Field(..., description="HMAC-SHA256 signing secret")
    jwt_algorithm: str = Field(default="HS256", description="JWT signing algorithm")

    # ── CORS ──────────────────────────────────────────────────────────────────
    cors_origins: List[str] = Field(
        default=["*"],
        description="Allowed CORS origins",
    )

    # ── Application ───────────────────────────────────────────────────────────
    debug: bool = Field(default=False, description="Enable debug mode (hides docs in prod)")
    app_name: str = Field(default="Assessment Intelligence Platform")

    @field_validator("jwt_secret")
    @classmethod
    def jwt_secret_minimum_entropy(cls, v: str) -> str:
        if len(v) < 32:
            raise ValueError(
                "JWT_SECRET must be at least 32 characters. "
                "Generate one: python -c \"import secrets; print(secrets.token_hex(32))\""
            )
        return v

    @field_validator("database_url")
    @classmethod
    def database_url_must_be_postgres(cls, v: str) -> str:
        if not re.match(r"^postgresql(\+\w+)?://", v):
            raise ValueError("DATABASE_URL must be a PostgreSQL connection string")
        return v

    @property
    def database_sync_url(self) -> str:
        """Synchronous psycopg2 URL for Alembic migrations."""
        return re.sub(
            r"^postgresql(\+\w+)?://",
            "postgresql+psycopg2://",
            self.database_url,
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """
    Return the application settings singleton.
    Cached after first call — settings are immutable at runtime.
    """
    return Settings()
