"""
BaseStage — foundation for all 14 pipeline stages.

Every stage subclasses BaseStage and implements execute().
The run() method provides:
  - Idempotency check (skips if already in completed_stages)
  - Running-state update (visible in job monitoring API immediately)
  - Stage timing
  - Completion recording (appends to completed_stages, updates stage_results)
  - Error recording in a fresh session (isolated from the failed session)
  - Structured logging on every transition

JSONB operations (completed_stages append, stage_results merge) use
text() SQL with PostgreSQL's || operator — cleaner than Python-side
JSONB array manipulation and avoids full-column rewrites.
"""
from __future__ import annotations

import json
import logging
import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text, update
from sqlalchemy.orm import Session

from pipeline.exceptions import PipelineTransientError
from pipeline.models import IngestionError, IngestionJob

logger = logging.getLogger(__name__)


class BaseStage(ABC):
    """
    Abstract base for all ingestion pipeline stages.

    Subclass contract:
        class PreProcessingStage(BaseStage):
            stage_name = "PRE_PROCESSING"

            def execute(self, session: Session, job: IngestionJob, **ctx) -> dict:
                ...
                return {"page_count": 24, "file_size_bytes": 1_234_567}
    """

    stage_name: str  # Must match ingestion_stage_enum value exactly

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def run(
        self,
        session: Session,
        job: IngestionJob,
        **ctx: Any,
    ) -> dict:
        """
        Run this stage with full idempotency, timing, and error handling.

        Returns the stage result dict (also stored in job.stage_results).
        If the stage was already completed, returns the cached result immediately.

        Transaction contract:
            - Marks running: small commit (updates UI immediately)
            - Calls execute(): session is open, no commit inside execute()
            - Records completion: appends to completed_stages, commits
            - On failure: rolls back, records error via fresh session
        """
        if self._is_already_complete(job):
            logger.info(
                "stage=%s job=%s status=skipped reason=already_complete",
                self.stage_name, job.id,
            )
            return self._cached_result(job)

        logger.info("stage=%s job=%s status=starting", self.stage_name, job.id)

        # Mark running — commit immediately so the monitoring API reflects the state
        session.execute(
            text("""
                UPDATE ingestion_jobs
                SET current_stage = CAST(:stage AS ingestion_stage_enum),
                    updated_at    = NOW()
                WHERE id = :job_id
            """),
            {"stage": self.stage_name, "job_id": str(job.id)},
        )
        session.commit()

        start_ms = time.monotonic()
        try:
            result: dict = self.execute(session, job, **ctx)
            duration_ms  = int((time.monotonic() - start_ms) * 1000)

            self._record_completion(session, job, duration_ms, result)
            session.commit()

            logger.info(
                "stage=%s job=%s status=complete duration_ms=%d",
                self.stage_name, job.id, duration_ms,
            )
            return result

        except Exception as exc:
            duration_ms = int((time.monotonic() - start_ms) * 1000)
            session.rollback()

            logger.exception(
                "stage=%s job=%s status=failed duration_ms=%d error=%s",
                self.stage_name, job.id, duration_ms, exc,
            )
            self._record_error(job, exc)
            raise

    # ------------------------------------------------------------------
    # Abstract — implemented by each stage
    # ------------------------------------------------------------------

    @abstractmethod
    def execute(self, session: Session, job: IngestionJob, **ctx: Any) -> dict:
        """
        Stage-specific logic.

        Args:
            session: Active SQLAlchemy session. Do NOT call session.commit().
            job:     Current IngestionJob ORM object (refreshed before this call).
            **ctx:   Results from previous stages, passed by the pipeline task.

        Returns:
            A dict of stage-specific results (stored in stage_results[stage_name]).
        """

    # ------------------------------------------------------------------
    # Idempotency helpers
    # ------------------------------------------------------------------

    def _is_already_complete(self, job: IngestionJob) -> bool:
        if not job.completed_stages:
            return False
        return any(
            s.get("stage") == self.stage_name
            for s in job.completed_stages
        )

    def _cached_result(self, job: IngestionJob) -> dict:
        if job.stage_results and self.stage_name in job.stage_results:
            return job.stage_results[self.stage_name]
        return {}

    # ------------------------------------------------------------------
    # Completion recording
    # ------------------------------------------------------------------

    def _record_completion(
        self,
        session:     Session,
        job:         IngestionJob,
        duration_ms: int,
        result:      dict,
    ) -> None:
        """
        Append to completed_stages and merge into stage_results using
        PostgreSQL's || JSONB operator. Both updates are atomic.
        """
        now = datetime.now(timezone.utc).isoformat()
        session.execute(
            text("""
                UPDATE ingestion_jobs
                SET
                    completed_stages = completed_stages || CAST(:new_entry AS jsonb),
                    stage_results    = stage_results    || CAST(:stage_result AS jsonb),
                    updated_at       = NOW()
                WHERE id = :job_id
            """),
            {
                "job_id":       str(job.id),
                "new_entry":    json.dumps([{
                    "stage":        self.stage_name,
                    "completed_at": now,
                    "duration_ms":  duration_ms,
                }]),
                "stage_result": json.dumps({self.stage_name: result}),
            },
        )

    # ------------------------------------------------------------------
    # Error recording — always uses a fresh session
    # ------------------------------------------------------------------

    def _record_error(self, job: IngestionJob, exc: Exception) -> None:
        """
        Record the error and (for non-transient failures) mark the job FAILED.

        Opens a fresh session so that the original session's rollback does not
        prevent the error from being persisted.
        """
        from pipeline.database import PipelineSessionLocal  # local import avoids circular

        is_transient = isinstance(exc, PipelineTransientError)

        try:
            with PipelineSessionLocal() as err_session:
                error = IngestionError(
                    job_id        = job.id,
                    tenant_id     = job.tenant_id,
                    stage         = self.stage_name,
                    retry_attempt = job.retry_count,
                    error_code    = type(exc).__name__,
                    error_message = str(exc)[:2000],
                    raw_context   = getattr(exc, "context", {}),
                )
                err_session.add(error)

                if not is_transient:
                    # Mark job FAILED — pipeline will not retry
                    err_session.execute(
                        text("""
                            UPDATE ingestion_jobs
                            SET
                                status       = 'FAILED',
                                completed_at = NOW(),
                                updated_at   = NOW()
                            WHERE id = :job_id
                        """),
                        {"job_id": str(job.id)},
                    )
                    # Update ingestion_set status to reflect at least one failure
                    err_session.execute(
                        text("""
                            UPDATE ingestion_sets
                            SET
                                status     = CAST(CASE
                                    WHEN status = CAST('COMPLETE' AS ingestion_set_status_enum)
                                    THEN 'PARTIALLY_COMPLETE'
                                    ELSE 'FAILED'
                                END AS ingestion_set_status_enum),
                                updated_at = NOW()
                            WHERE id = :set_id
                        """),
                        {"set_id": str(job.set_id)},
                    )

                err_session.commit()

        except Exception as record_exc:
            # Never let error recording mask the original exception
            logger.error(
                "stage=%s job=%s CRITICAL: failed to record error: %s",
                self.stage_name, job.id, record_exc,
            )
