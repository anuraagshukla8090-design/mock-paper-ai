"""
Async SQLAlchemy engine and session factory.

One engine per process — created at module import time.
The session factory creates a new AsyncSession per request.
"""
from __future__ import annotations

import re

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_settings


def _build_async_url(raw: str) -> str:
    """Ensure the URL uses the asyncpg driver."""
    return re.sub(
        r"^postgresql(\+\w+)?://",
        "postgresql+asyncpg://",
        raw,
    )


def _create_engine() -> AsyncEngine:
    settings = get_settings()
    return create_async_engine(
        _build_async_url(settings.database_url),
        pool_size=20,
        max_overflow=40,
        pool_pre_ping=True,
        pool_recycle=3600,
        echo=settings.debug,
    )


engine: AsyncEngine = _create_engine()

async_session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)
