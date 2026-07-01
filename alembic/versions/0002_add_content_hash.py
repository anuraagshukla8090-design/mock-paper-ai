"""Add content_hash to questions table.

Adds a SHA-256 deduplication column to the questions table and a partial
index to make exact-duplicate lookups fast (used by Stage 10 + Stage 12
of the ingestion pipeline).

Revision ID:  0002
Revises:      0001
Created:      2026-06-25
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision      = "0002"
down_revision = "0001"
branch_labels = None
depends_on    = None


def _e(sql: str) -> None:
    """Execute raw SQL via op.execute(sa.text(...)). Matches 0001 pattern."""
    op.execute(sa.text(sql))


# ===========================================================================
# UPGRADE
# ===========================================================================

def upgrade() -> None:
    _add_column()
    _create_index()


def _add_column() -> None:
    """
    Add content_hash TEXT column to questions.

    - nullable — existing rows get NULL; pipeline populates on next ingest.
    - No server_default — the value is always set explicitly by the pipeline.
    """
    _e("""
        ALTER TABLE questions
        ADD COLUMN IF NOT EXISTS content_hash TEXT
    """)


def _create_index() -> None:
    """
    Partial index on (tenant_id, content_hash) excluding deleted rows.

    Used by:
      Stage 10 (DUPLICATE_CHECK)  — exact-match look-up before Qdrant ANN.
      Stage 12 (WRITE_TO_POSTGRESQL) — retry-safety look-up (same job_id + hash).
    Partial (WHERE is_deleted = FALSE) keeps the index lean as soft-deletes
    accumulate over time.
    """
    _e("""
        CREATE INDEX IF NOT EXISTS idx_questions_content_hash
        ON questions (tenant_id, content_hash)
        WHERE is_deleted = FALSE
    """)


# ===========================================================================
# DOWNGRADE
# ===========================================================================

def downgrade() -> None:
    _drop_index()
    _drop_column()


def _drop_index() -> None:
    _e("DROP INDEX IF EXISTS idx_questions_content_hash")


def _drop_column() -> None:
    _e("""
        ALTER TABLE questions
        DROP COLUMN IF EXISTS content_hash
    """)
