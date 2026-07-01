"""
Synchronous SQLAlchemy engine and session factory for pipeline use.

The pipeline runs inside Celery workers (synchronous).
Async sessions are NOT used here — only in the FastAPI layer.

RLS is activated once per session via set_rls_context(), using
is_local=FALSE so the setting persists across per-stage commits.
"""
from __future__ import annotations

import re
from contextlib import contextmanager
from typing import Generator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from pipeline.config import get_pipeline_settings


def _sync_url(raw: str) -> str:
    """Normalise any postgres:// variant to postgresql+psycopg2://."""
    return re.sub(r"^postgresql(\+\w+)?://", "postgresql+psycopg2://", raw)


def _make_engine():
    settings = get_pipeline_settings()
    return create_engine(
        _sync_url(settings.database_url),
        pool_size=5,
        max_overflow=10,
        pool_pre_ping=True,
        pool_recycle=1800,
        echo=False,
    )


_engine = _make_engine()

PipelineSessionLocal: sessionmaker[Session] = sessionmaker(
    bind=_engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)


@contextmanager
def pipeline_session() -> Generator[Session, None, None]:
    """
    Session context manager for pipeline use.

    Does NOT auto-commit. Each stage commits its own progress.
    Rolls back and closes on any unhandled exception.
    """
    session = PipelineSessionLocal()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def set_rls_context(session: Session, tenant_id: str, user_id: str) -> None:
    """
    Activate RLS for this session using session-level set_config
    (is_local=FALSE — persists across commits on the same connection).

    The pipeline acts as COACHING_ADMIN for the tenant that owns the job.
    Questions are attributed to the user who triggered the ingestion batch.
    """
    session.execute(
        text("""
            SELECT
                set_config('app.current_tenant_id', :tenant_id, FALSE),
                set_config('app.current_user_id',   :user_id,   FALSE),
                set_config('app.current_role',       'COACHING_ADMIN', FALSE)
        """),
        {"tenant_id": tenant_id, "user_id": user_id},
    )
