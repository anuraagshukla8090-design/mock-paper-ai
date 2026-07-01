"""Alembic environment.

DATABASE_URL environment variable must be set before running any migration.
Format: postgresql://user:password@host:port/database
        postgresql+asyncpg://...   (async prefix is stripped automatically)

Alembic always runs synchronously using psycopg2.
FastAPI uses asyncpg at runtime — the two coexist without conflict.
"""
from __future__ import annotations

import logging
import os
import re
from logging.config import fileConfig

import sqlalchemy as sa
from alembic import context

# ── Alembic config object ────────────────────────────────────────────────────
config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

logger = logging.getLogger("alembic.env")

# ── DATABASE_URL ─────────────────────────────────────────────────────────────
_raw_url: str = os.environ.get("DATABASE_URL", "").strip()
if not _raw_url:
    raise RuntimeError(
        "DATABASE_URL is not set. "
        "Export it before running Alembic.\n"
        "Example: postgresql://user:pass@localhost:5432/assessment_platform"
    )

# Normalise to synchronous psycopg2 driver regardless of what was provided.
# postgresql+asyncpg://... → postgresql+psycopg2://...
# postgresql://...         → postgresql+psycopg2://...
_sync_url: str = re.sub(
    r"^postgresql(\+\w+)?://",
    "postgresql+psycopg2://",
    _raw_url,
)

# ── target_metadata = None ───────────────────────────────────────────────────
# All migrations are hand-written SQL. Autogenerate is disabled.
# The raw SQL DDL is the canonical schema definition.
target_metadata = None


def run_migrations_offline() -> None:
    """Emit SQL to stdout without a live connection (--sql flag)."""
    context.configure(
        url=_sync_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations against a live database."""
    engine = sa.create_engine(
        _sync_url,
        # NullPool: migrations are one-shot; pooling adds no value and
        # can leave stale connections after the process exits.
        poolclass=sa.pool.NullPool,
    )
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
