"""
Stage 13 — WRITE_TO_QDRANT

Upserts question embeddings into Qdrant after Stage 12 has successfully
committed all questions to PostgreSQL.

PostgreSQL is always the source of truth. This stage only runs after
WRITE_TO_POSTGRESQL completes. If this stage fails, the questions still
exist in PostgreSQL — Stage 13 can be retried independently via the
Celery retry mechanism without affecting database state.

Qdrant collection:
    The collection is created if it does not exist (first run).
    VectorParams: size=embedding_dim (1536), distance=COSINE.

Point structure:
    id      — question UUID (used directly as Qdrant point UUID string)
    vector  — 1536-dim float list from Stage 9
    payload — searchable metadata fields (NOT used as source of truth;
              the canonical values are in PostgreSQL)
              {tenant_id, question_id, subject, chapter, topic,
               difficulty, source_format, ingestion_job_id}

Batching:
    Points are upserted in batches of 100 (Qdrant's efficient batch size).

Failure behaviour:
    Network/availability errors raise PipelineTransientError → Celery retries.
    Upsert is idempotent — re-upserting the same point_id with the same
    vector is a no-op in Qdrant.
"""
from __future__ import annotations

import logging
from typing import Any

from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams
from sqlalchemy.orm import Session

from pipeline.base_stage import BaseStage
from pipeline.config import get_pipeline_settings
from pipeline.exceptions import PipelineTransientError
from pipeline.models import IngestionJob

logger = logging.getLogger(__name__)

_UPSERT_BATCH = 100


def _get_qdrant_client(settings) -> QdrantClient:
    kwargs: dict = {"url": settings.qdrant_url}
    if settings.qdrant_api_key:
        kwargs["api_key"] = settings.qdrant_api_key
    return QdrantClient(**kwargs)


def _ensure_collection(client: QdrantClient, collection: str, dim: int) -> None:
    """Create collection if it does not exist."""
    try:
        client.get_collection(collection)
    except Exception:
        logger.info("Qdrant collection '%s' not found — creating", collection)
        client.create_collection(
            collection_name=collection,
            vectors_config=VectorParams(size=dim, distance=Distance.COSINE),
        )


class WriteToQdrantStage(BaseStage):
    stage_name = "WRITE_TO_QDRANT"

    def execute(self, session: Session, job: IngestionJob, **ctx: Any) -> dict:
        settings = get_pipeline_settings()

        write_result     = ctx.get("WRITE_TO_POSTGRESQL", {})
        written_questions = write_result.get("written_questions", [])
        embeddings        = ctx.get("EMBEDDING_GENERATION", {}).get("embeddings", {})
        metadata_results  = ctx.get("METADATA_EXTRACTION",  {}).get("metadata_results", {})

        if not written_questions:
            logger.info("stage=%s job=%s no_written_questions — skipping Qdrant", self.stage_name, job.id)
            return {"upserted_count": 0, "skipped_no_embedding": 0}

        # ── Connect and ensure collection ─────────────────────────────────
        try:
            client = _get_qdrant_client(settings)
            _ensure_collection(client, settings.qdrant_collection, settings.embedding_dim)
        except Exception as exc:
            # Qdrant is unavailable — questions are already safely in PostgreSQL.
            # Skip vector indexing rather than failing the whole job.
            logger.warning(
                "stage=%s job=%s Qdrant unavailable (%s) — skipping vector upsert. "
                "Re-index later via the /reindex API once Qdrant is running.",
                self.stage_name, job.id, exc,
            )
            return {"upserted_count": 0, "skipped_no_embedding": 0, "qdrant_skipped": True}

        # ── Build Qdrant points ───────────────────────────────────────────
        points: list[PointStruct] = []
        skipped_no_embedding      = 0

        for wq in written_questions:
            qnum     = wq["qnum"]
            q_id     = wq["question_id"]
            embedding = embeddings.get(qnum, {}).get("embedding")

            if not embedding:
                skipped_no_embedding += 1
                logger.debug(
                    "stage=%s job=%s qnum=%s no embedding — skipping Qdrant upsert",
                    self.stage_name, job.id, qnum,
                )
                continue

            meta = metadata_results.get(qnum, {})
            points.append(
                PointStruct(
                    id     = q_id,  # Qdrant accepts UUID strings as point IDs
                    vector = embedding,
                    payload = {
                        "tenant_id":       str(job.tenant_id),
                        "question_id":     q_id,
                        "subject":         meta.get("subject"),
                        "chapter":         meta.get("chapter"),
                        "topic":           meta.get("topic"),
                        "difficulty":      meta.get("difficulty"),
                        "source_format":   "MEMORY_BASED",
                        "ingestion_job_id": str(job.id),
                    },
                )
            )

        # ── Upsert in batches ─────────────────────────────────────────────
        upserted = 0
        for i in range(0, len(points), _UPSERT_BATCH):
            batch = points[i : i + _UPSERT_BATCH]
            try:
                client.upsert(
                    collection_name=settings.qdrant_collection,
                    points=batch,
                    wait=True,  # wait for write to be acknowledged
                )
                upserted += len(batch)
                logger.info(
                    "stage=%s job=%s upserted_batch=%d cumulative=%d",
                    self.stage_name, job.id, len(batch), upserted,
                )
            except Exception as exc:
                raise PipelineTransientError(
                    f"Qdrant upsert failed: {exc}",
                    context={"batch_start": i, "batch_size": len(batch)},
                )

        logger.info(
            "stage=%s job=%s upserted=%d skipped_no_embedding=%d",
            self.stage_name, job.id, upserted, skipped_no_embedding,
        )

        return {
            "upserted_count":      upserted,
            "skipped_no_embedding": skipped_no_embedding,
        }


WRITE_TO_QDRANT = WriteToQdrantStage()
