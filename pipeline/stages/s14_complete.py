"""
Stage 14 — COMPLETE

Final stage of the pipeline. Marks the job and its parent ingestion set
as complete and records total processing time.

Job status transition: RUNNING → COMPLETE
Set status logic:
    - If all sibling jobs in the set are COMPLETE → set status = COMPLETE
    - If any sibling is FAILED → set status = PARTIALLY_COMPLETE
    - If siblings are still running → set status remains IN_PROGRESS

This stage does NOT raise errors that would mark the job FAILED —
if anything goes wrong here, we log a warning and return what we can.
The job is already fully written to PostgreSQL and Qdrant by this point.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from pipeline.base_stage import BaseStage
from pipeline.models import IngestionJob

logger = logging.getLogger(__name__)


class CompleteStage(BaseStage):
    stage_name = "COMPLETE"

    def execute(self, session: Session, job: IngestionJob, **ctx: Any) -> dict:
        write_result  = ctx.get("WRITE_TO_POSTGRESQL", {})
        qdrant_result = ctx.get("WRITE_TO_QDRANT", {})

        total_written  = write_result.get("total_written", 0)
        total_skipped  = write_result.get("total_skipped", 0)
        qdrant_count   = qdrant_result.get("upserted_count", 0)

        now = datetime.now(timezone.utc)

        # ── Compute total duration ────────────────────────────────────────
        duration_ms = 0
        try:
            session.refresh(job)
            if job.started_at:
                delta = now - job.started_at.replace(tzinfo=timezone.utc)
                duration_ms = int(delta.total_seconds() * 1000)
        except Exception as exc:
            logger.warning("stage=%s job=%s could not compute duration: %s", self.stage_name, job.id, exc)

        # ── Mark job COMPLETE ─────────────────────────────────────────────
        session.execute(
            text("""
                UPDATE ingestion_jobs
                SET
                    status            = 'COMPLETE',
                    completed_at      = NOW(),
                    total_duration_ms = :duration_ms,
                    updated_at        = NOW()
                WHERE id = :job_id
            """),
            {"duration_ms": duration_ms, "job_id": str(job.id)},
        )

        # ── Update ingestion_set status ───────────────────────────────────
        try:
            counts = session.execute(
                text("""
                    SELECT
                        COUNT(*) FILTER (WHERE status NOT IN ('COMPLETE', 'FAILED')) AS running,
                        COUNT(*) FILTER (WHERE status = 'FAILED')                   AS failed
                    FROM ingestion_jobs
                    WHERE set_id = :set_id
                      AND id    != :job_id
                """),
                {"set_id": str(job.set_id), "job_id": str(job.id)},
            ).fetchone()

            running_siblings = counts.running if counts else 0
            failed_siblings  = counts.failed  if counts else 0

            if running_siblings == 0:
                set_status = "PARTIALLY_COMPLETE" if failed_siblings > 0 else "COMPLETE"
                session.execute(
                    text("""
                        UPDATE ingestion_sets
                        SET
                            status     = CAST(:status AS ingestion_set_status_enum),
                            updated_at = NOW()
                        WHERE id = :set_id
                    """),
                    {"status": set_status, "set_id": str(job.set_id)},
                )
                logger.info(
                    "stage=%s job=%s ingestion_set=%s status=%s",
                    self.stage_name, job.id, job.set_id, set_status,
                )

        except Exception as exc:
            logger.warning(
                "stage=%s job=%s failed to update ingestion_set status: %s",
                self.stage_name, job.id, exc,
            )

        logger.info(
            "stage=%s job=%s COMPLETE duration_ms=%d written=%d skipped=%d qdrant=%d",
            self.stage_name, job.id, duration_ms,
            total_written, total_skipped, qdrant_count,
        )

        return {
            "duration_ms":    duration_ms,
            "total_written":  total_written,
            "total_skipped":  total_skipped,
            "qdrant_written": qdrant_count,
        }


COMPLETE = CompleteStage()
