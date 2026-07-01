"""
Stage 10 — DUPLICATE_CHECK

Detects questions that are near-exact or semantic duplicates of questions
already in the database for this tenant.

Two-pass detection:

  Pass 1 — Content hash (SHA-256 of normalised question text)
    Fast, exact match. Normalisation: lowercase, collapse whitespace,
    strip punctuation. Hash stored on questions row (content_hash column
    if present — see migration). This catches copy-paste duplicates.

  Pass 2 — Embedding cosine similarity via Qdrant
    Compares the Stage 9 embedding against the tenant's Qdrant collection.
    Questions with similarity >= duplicate_threshold (from tenant_settings)
    are flagged as semantic duplicates.

    The Qdrant search is scoped to the tenant's collection with a filter
    on metadata.tenant_id — RLS applies at the PostgreSQL layer but
    Qdrant uses a payload filter instead.

Per-question output:
    is_duplicate      — bool
    duplicate_type    — "EXACT" | "SEMANTIC" | None
    duplicate_of      — existing question_id (str UUID) or None
    similarity_score  — float 0.0–1.0 (only for SEMANTIC)

Questions flagged as EXACT duplicates are skipped in Stage 12
(WRITE_TO_POSTGRESQL) — they are not written at all.

Questions flagged as SEMANTIC duplicates are written but routed to the
review queue as DUPLICATE_CONFLICT category in Stage 11.

Qdrant availability:
    If Qdrant is unreachable, Pass 2 is skipped with a warning and all
    questions proceed as non-duplicates. This keeps the pipeline running
    even when Qdrant is temporarily down.
"""
from __future__ import annotations

import hashlib
import logging
import re
from typing import Any

from qdrant_client import QdrantClient
from qdrant_client.models import Filter, FieldCondition, MatchValue
from sqlalchemy import text
from sqlalchemy.orm import Session

from pipeline.base_stage import BaseStage
from pipeline.config import get_pipeline_settings
from pipeline.models import IngestionJob, TenantSettings

logger = logging.getLogger(__name__)

_NORMALISE_RE = re.compile(r"[^a-z0-9 ]")
_WS_RE        = re.compile(r"\s+")


def _normalise(text_str: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace."""
    lower = text_str.lower()
    clean = _NORMALISE_RE.sub("", lower)
    return _WS_RE.sub(" ", clean).strip()


def _content_hash(question_text: str) -> str:
    return hashlib.sha256(_normalise(question_text).encode()).hexdigest()


def _get_qdrant_client(settings) -> QdrantClient | None:
    """Return a Qdrant client, or None if unreachable."""
    try:
        kwargs: dict = {"url": settings.qdrant_url}
        if settings.qdrant_api_key:
            kwargs["api_key"] = settings.qdrant_api_key
        return QdrantClient(**kwargs)
    except Exception as exc:
        logger.warning("stage=DUPLICATE_CHECK qdrant_unavailable=%s — skipping semantic check", exc)
        return None


class DuplicateCheckStage(BaseStage):
    stage_name = "DUPLICATE_CHECK"

    def execute(self, session: Session, job: IngestionJob, **ctx: Any) -> dict:
        settings = get_pipeline_settings()

        q_result    = ctx.get("QUESTION_DETECTION", {})
        questions   = q_result.get("detected_questions", [])
        embeddings  = ctx.get("EMBEDDING_GENERATION", {}).get("embeddings", {})

        if not questions:
            return {"duplicate_results": {}, "exact_duplicates": 0, "semantic_duplicates": 0}

        # Load tenant duplicate threshold from tenant_settings
        ts = session.execute(
            text("SELECT high_confidence_threshold FROM tenant_settings WHERE tenant_id = :tid LIMIT 1"),
            {"tid": str(job.tenant_id)},
        ).fetchone()
        duplicate_threshold = float(ts.high_confidence_threshold) if ts else 0.95

        qdrant = _get_qdrant_client(settings)

        duplicate_results: dict[str, dict] = {}
        exact_count    = 0
        semantic_count = 0

        for q in questions:
            qnum     = q["question_number"]
            q_text   = q.get("question_text") or ""
            c_hash   = _content_hash(q_text)

            result = {
                "is_duplicate":    False,
                "duplicate_type":  None,
                "duplicate_of":    None,
                "similarity_score": None,
                "content_hash":    c_hash,
            }

            # ── Pass 1: Content hash (exact) ──────────────────────────────
            existing = session.execute(
                text("""
                    SELECT id FROM questions
                    WHERE tenant_id    = :tid
                      AND content_hash = :hash
                      AND is_deleted   = FALSE
                    LIMIT 1
                """),
                {"tid": str(job.tenant_id), "hash": c_hash},
            ).fetchone()

            if existing:
                result.update({
                    "is_duplicate":   True,
                    "duplicate_type": "EXACT",
                    "duplicate_of":   str(existing.id),
                })
                exact_count += 1
                duplicate_results[qnum] = result
                logger.info(
                    "stage=%s job=%s qnum=%s EXACT_DUPLICATE of %s",
                    self.stage_name, job.id, qnum, existing.id,
                )
                continue

            # ── Pass 2: Semantic similarity via Qdrant ────────────────────
            if qdrant is not None and qnum in embeddings:
                vector = embeddings[qnum]["embedding"]
                try:
                    hits = qdrant.search(
                        collection_name=settings.qdrant_collection,
                        query_vector=vector,
                        limit=1,
                        score_threshold=duplicate_threshold,
                        query_filter=Filter(
                            must=[
                                FieldCondition(
                                    key="tenant_id",
                                    match=MatchValue(value=str(job.tenant_id)),
                                )
                            ]
                        ),
                        with_payload=True,
                    )
                    if hits:
                        hit  = hits[0]
                        q_id = hit.payload.get("question_id") if hit.payload else None
                        result.update({
                            "is_duplicate":    True,
                            "duplicate_type":  "SEMANTIC",
                            "duplicate_of":    q_id,
                            "similarity_score": round(hit.score, 4),
                        })
                        semantic_count += 1
                        logger.info(
                            "stage=%s job=%s qnum=%s SEMANTIC_DUPLICATE score=%.4f of %s",
                            self.stage_name, job.id, qnum, hit.score, q_id,
                        )

                except Exception as qdrant_exc:
                    logger.warning(
                        "stage=%s job=%s qnum=%s qdrant_search_failed=%s — treating as non-duplicate",
                        self.stage_name, job.id, qnum, qdrant_exc,
                    )

            duplicate_results[qnum] = result

        logger.info(
            "stage=%s job=%s total=%d exact=%d semantic=%d",
            self.stage_name, job.id, len(questions), exact_count, semantic_count,
        )

        return {
            "duplicate_results": duplicate_results,
            "exact_duplicates":  exact_count,
            "semantic_duplicates": semantic_count,
        }


DUPLICATE_CHECK = DuplicateCheckStage()
