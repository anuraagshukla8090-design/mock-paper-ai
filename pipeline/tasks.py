"""
Celery tasks for the ingestion pipeline.

Tasks:

    process_ingestion_job
        The main 14-stage MEMORY_BASED pipeline. Runs all stages in sequence.
        Stages are idempotent — completed_stages is checked before each run.
        Transient errors (PipelineTransientError) trigger Celery retry with
        exponential backoff (5 min, 10 min, 15 min).
        Non-transient errors mark the job FAILED via base_stage._record_error.

    write_to_qdrant_async
        A lightweight async task dispatched from outside the pipeline
        (e.g. when a question is manually approved and needs re-indexing).
        Upserts a single question's vector into Qdrant.

Routing:
    process_ingestion_job → "ingestion" queue
    write_to_qdrant_async → "qdrant" queue
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import text

from pipeline.celery_app import celery_app
from pipeline.database import PipelineSessionLocal, set_rls_context
from pipeline.exceptions import PipelineTransientError, PipelineStageError
from pipeline.models import IngestionJob

# ── Stage singletons ──────────────────────────────────────────────────────────
from pipeline.stages.s01_pre_processing    import PRE_PROCESSING
from pipeline.stages.s02_text_extraction   import TEXT_EXTRACTION
from pipeline.stages.s03_layout_analysis   import LAYOUT_ANALYSIS
from pipeline.stages.s04_question_detection import QUESTION_DETECTION
from pipeline.stages.s05_answer_extraction  import ANSWER_EXTRACTION
from pipeline.stages.s06_diagram_detection  import DIAGRAM_DETECTION
from pipeline.stages.s07_formula_extraction import FORMULA_EXTRACTION
from pipeline.stages.s08_metadata_extraction import METADATA_EXTRACTION
from pipeline.stages.s09_embedding_generation import EMBEDDING_GENERATION
from pipeline.stages.s10_duplicate_check    import DUPLICATE_CHECK
from pipeline.stages.s11_confidence_routing import CONFIDENCE_ROUTING
from pipeline.stages.s12_write_to_postgresql import WRITE_TO_POSTGRESQL
from pipeline.stages.s13_write_to_qdrant    import WRITE_TO_QDRANT
from pipeline.stages.s14_complete           import COMPLETE

logger = logging.getLogger(__name__)


@celery_app.task(
    name="ingestion.process_job",
    bind=True,
    max_retries=3,
    queue="ingestion",
)
def process_ingestion_job(
    self,
    job_id:    str,
    tenant_id: str,
    user_id:   str,
) -> dict:
    """
    Execute the 14-stage MEMORY_BASED ingestion pipeline for one job.

    Args:
        job_id:    UUID string of the IngestionJob to process.
        tenant_id: UUID string of the tenant. Used to set RLS context.
        user_id:   UUID string of the user who triggered ingestion.

    Returns:
        {"job_id": job_id, "status": "COMPLETE"} on success.

    Raises:
        PipelineTransientError → Celery retries (max 3 times, exponential backoff).
        PipelineStageError     → Job marked FAILED, no retry.
    """
    logger.info(
        "task=process_ingestion_job job_id=%s tenant_id=%s attempt=%d",
        job_id, tenant_id, self.request.retries + 1,
    )

    session = PipelineSessionLocal()
    try:
        # ── Set RLS context (session-level — persists across commits) ─────
        set_rls_context(session, tenant_id, user_id)
        session.commit()

        # ── Load job ──────────────────────────────────────────────────────
        job = session.get(IngestionJob, job_id)
        if not job:
            raise PipelineStageError(f"IngestionJob {job_id} not found")

        # ── Mark RUNNING (idempotent on retry) ────────────────────────────
        session.execute(
            text("""
                UPDATE ingestion_jobs
                SET
                    status         = 'RUNNING',
                    started_at     = COALESCE(started_at, NOW()),
                    celery_task_id = :task_id,
                    retry_count    = :retries,
                    updated_at     = NOW()
                WHERE id = :job_id
                  AND status IN ('PENDING', 'RUNNING')
            """),
            {
                "task_id": self.request.id or "",
                "retries": self.request.retries,
                "job_id":  job_id,
            },
        )
        session.commit()
        session.refresh(job)

        # ── Stage runner ──────────────────────────────────────────────────
        ctx: dict = {}

        def run(stage):
            """Refresh job state then execute stage with accumulated ctx."""
            session.refresh(job)
            result = stage.run(session, job, **ctx)
            ctx[stage.stage_name] = result

        # ── 14 stages in sequence ─────────────────────────────────────────
        run(PRE_PROCESSING)      # Stage 1
        run(TEXT_EXTRACTION)     # Stage 2
        run(LAYOUT_ANALYSIS)     # Stage 3
        run(QUESTION_DETECTION)  # Stage 4
        run(ANSWER_EXTRACTION)   # Stage 5
        run(DIAGRAM_DETECTION)   # Stage 6
        run(FORMULA_EXTRACTION)  # Stage 7
        run(METADATA_EXTRACTION) # Stage 8  ← Anthropic LLM
        run(EMBEDDING_GENERATION)# Stage 9  ← OpenAI embeddings
        run(DUPLICATE_CHECK)     # Stage 10 ← SHA-256 + Qdrant ANN
        run(CONFIDENCE_ROUTING)  # Stage 11 ← weighted composite score
        run(WRITE_TO_POSTGRESQL) # Stage 12 ← all ORM writes
        run(WRITE_TO_QDRANT)     # Stage 13 ← vector upsert
        run(COMPLETE)            # Stage 14 ← finalize job + set

        logger.info("task=process_ingestion_job job_id=%s DONE", job_id)
        return {"job_id": job_id, "status": "COMPLETE"}

    except SoftTimeLimitExceeded:
        logger.error(
            "task=process_ingestion_job job_id=%s SOFT_TIME_LIMIT — worker recycling",
            job_id,
        )
        raise

    except PipelineTransientError as exc:
        countdown = 300 * (self.request.retries + 1)  # 5 min, 10 min, 15 min
        logger.warning(
            "task=process_ingestion_job job_id=%s TRANSIENT_ERROR=%s — retry in %ds",
            job_id, exc, countdown,
        )
        raise self.retry(exc=exc, countdown=countdown)

    except Exception as exc:
        # Non-transient errors: base_stage._record_error() already marked
        # the job FAILED. Just log and propagate.
        logger.exception(
            "task=process_ingestion_job job_id=%s FATAL_ERROR=%s",
            job_id, exc,
        )
        raise

    finally:
        session.close()


@celery_app.task(
    name="ingestion.write_to_qdrant",
    bind=False,
    max_retries=5,
    queue="qdrant",
)
def write_to_qdrant_async(
    question_id:   str,
    tenant_id:     str,
    embedding:     list[float],
    payload:       dict,
) -> dict:
    """
    Async single-question Qdrant upsert.

    Dispatched by the review/approval API when a question transitions to
    APPROVED and needs to be (re-)indexed. Separate from the pipeline task
    so it runs on the lower-priority "qdrant" queue.

    Args:
        question_id: UUID string of the question to index.
        tenant_id:   UUID string for payload scoping.
        embedding:   1536-dim float list.
        payload:     Metadata dict for the Qdrant point.
    """
    from qdrant_client import QdrantClient
    from qdrant_client.models import PointStruct
    from pipeline.config import get_pipeline_settings

    settings = get_pipeline_settings()
    try:
        kwargs: dict = {"url": settings.qdrant_url}
        if settings.qdrant_api_key:
            kwargs["api_key"] = settings.qdrant_api_key
        client = QdrantClient(**kwargs)

        client.upsert(
            collection_name=settings.qdrant_collection,
            points=[PointStruct(id=question_id, vector=embedding, payload=payload)],
            wait=True,
        )
        logger.info("task=write_to_qdrant_async question_id=%s upserted", question_id)
        return {"question_id": question_id, "status": "upserted"}

    except Exception as exc:
        raise write_to_qdrant_async.retry(exc=exc, countdown=60)
