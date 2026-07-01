"""
Search service — three search modes.

All three functions follow the same pattern:
  1. Resolve search vector (embed query text or retrieve from Qdrant).
  2. Search Qdrant for candidate question_ids (semantic / similar) OR skip
     this step (filter search).
  3. Hydrate full question data from PostgreSQL via a single JOIN query.
  4. Attach similarity scores and return.

Design choices:
  - Qdrant AsyncQdrantClient + AsyncOpenAI are instantiated per-request.
    They are lightweight TCP connection wrappers; there is no benefit to
    keeping them alive across requests in a stateless API.
  - PostgreSQL hydration uses raw SQL (no ORM) for efficient LEFT JOINs.
  - The `q.id::text = ANY(:ids)` pattern is used for UUID list binding
    with asyncpg. Casting to text avoids driver-level UUID array issues.
  - Filter search uses a dynamic WHERE clause built from a conditions list;
    all values are bound parameters — never interpolated into the SQL string.
  - SUPER_ADMIN sees all tenants; other roles are scoped by tenant_id via RLS.
    The explicit tenant_id filter in every query is belt-and-suspenders.
"""
from __future__ import annotations

import logging
from math import ceil
from typing import Any, Optional
from uuid import UUID

import openai
from fastapi import HTTPException, status
from qdrant_client import AsyncQdrantClient
from qdrant_client.models import FieldCondition, Filter, MatchValue
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.search.schemas import (
    FilterSearchRequest,
    FilterSearchResponse,
    QuestionResult,
    SemanticSearchRequest,
    SemanticSearchResponse,
    SimilarSearchResponse,
)
from app.core.security import CurrentUser
from pipeline.config import get_pipeline_settings

logger = logging.getLogger(__name__)


# ── Shared helpers ────────────────────────────────────────────────────────────

def _qdrant_client() -> AsyncQdrantClient:
    s = get_pipeline_settings()
    kwargs: dict = {"url": s.qdrant_url}
    if s.qdrant_api_key:
        kwargs["api_key"] = s.qdrant_api_key
    return AsyncQdrantClient(**kwargs)


async def _embed_text(text_input: str) -> list[float]:
    """Embed a string using OpenAI text-embedding-3-small."""
    s      = get_pipeline_settings()
    client = openai.AsyncOpenAI(api_key=s.openai_api_key)
    resp   = await client.embeddings.create(
        model=s.embedding_model,
        input=text_input,
    )
    return resp.data[0].embedding


_HYDRATE_SQL = """
    SELECT
        q.id::text                AS id,
        q.question_number,
        q.question_text,
        q.question_text_latex,
        q.options,
        q.question_type::text     AS question_type,
        q.subject,
        q.has_formula,
        q.has_diagram,
        q.status::text            AS status,
        qm.chapter,
        qm.topic,
        qm.difficulty::text       AS difficulty,
        qs.exam_name::text        AS exam_name,
        qs.is_memory_based
    FROM questions q
    LEFT JOIN question_metadata qm ON qm.question_id = q.id
    LEFT JOIN question_sources  qs ON qs.question_id = q.id
    WHERE q.id::text = ANY(CAST(:ids AS TEXT[]))
      AND q.tenant_id = CAST(:tenant_id AS UUID)
      AND q.is_deleted = FALSE
"""


async def _hydrate(
    db:        AsyncSession,
    ids:       list[str],
    tenant_id: str,
) -> dict[str, dict[str, Any]]:
    """
    Fetch full question rows for the given UUID strings.
    Returns {id_str: row_dict}.
    """
    if not ids:
        return {}
    rows   = (await db.execute(text(_HYDRATE_SQL), {"ids": ids, "tenant_id": tenant_id})).fetchall()
    return {str(r.id): dict(r._mapping) for r in rows}


def _to_result(row: dict[str, Any], score: Optional[float] = None) -> QuestionResult:
    return QuestionResult(
        id                  = UUID(row["id"]),
        question_number     = row.get("question_number"),
        question_text       = row.get("question_text") or "",
        question_text_latex = row.get("question_text_latex"),
        options             = row.get("options"),
        question_type       = row.get("question_type") or "UNKNOWN",
        subject             = row.get("subject") or "Unknown",
        has_formula         = bool(row.get("has_formula")),
        has_diagram         = bool(row.get("has_diagram")),
        status              = row.get("status") or "UNKNOWN",
        chapter             = row.get("chapter"),
        topic               = row.get("topic"),
        difficulty          = row.get("difficulty"),
        exam_name           = row.get("exam_name"),
        is_memory_based     = row.get("is_memory_based"),
        similarity_score    = round(score, 4) if score is not None else None,
    )


# ── Semantic search ───────────────────────────────────────────────────────────

async def semantic_search(
    db:           AsyncSession,
    current_user: CurrentUser,
    body:         SemanticSearchRequest,
) -> SemanticSearchResponse:
    tenant_id = str(current_user.tenant_id)

    # 1. Embed query
    try:
        query_vector = await _embed_text(body.query)
    except openai.OpenAIError as exc:
        logger.error("semantic_search embed_failed=%s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Embedding service unavailable — try again shortly.",
        )

    # 2. Build Qdrant payload filter
    must: list[FieldCondition] = [
        FieldCondition(key="tenant_id", match=MatchValue(value=tenant_id))
    ]
    if body.subject:
        must.append(FieldCondition(key="subject",    match=MatchValue(value=body.subject)))
    if body.chapter:
        must.append(FieldCondition(key="chapter",    match=MatchValue(value=body.chapter)))
    if body.difficulty:
        must.append(FieldCondition(key="difficulty", match=MatchValue(value=body.difficulty)))
    if body.exam_name:
        must.append(FieldCondition(key="exam_name",  match=MatchValue(value=body.exam_name)))

    qdrant = _qdrant_client()
    s      = get_pipeline_settings()

    # 3. ANN search
    try:
        hits = await qdrant.search(
            collection_name = s.qdrant_collection,
            query_vector    = query_vector,
            limit           = body.limit,
            score_threshold = body.min_score,
            query_filter    = Filter(must=must),
            with_payload    = False,
        )
    except Exception as exc:
        logger.error("semantic_search qdrant_failed=%s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Vector search unavailable — try again shortly.",
        )
    finally:
        await qdrant.close()

    if not hits:
        return SemanticSearchResponse(query=body.query, total=0, results=[])

    # 4. Hydrate from PostgreSQL (preserves Qdrant score order)
    score_map = {str(h.id): h.score for h in hits}
    rows      = await _hydrate(db, list(score_map.keys()), tenant_id)

    results = sorted(
        [_to_result(row, score_map[qid]) for qid, row in rows.items()],
        key=lambda r: r.similarity_score or 0,
        reverse=True,
    )

    logger.info(
        "semantic_search tenant=%s query_len=%d hits=%d returned=%d",
        tenant_id, len(body.query), len(hits), len(results),
    )
    return SemanticSearchResponse(query=body.query, total=len(results), results=results)


# ── Filter search ─────────────────────────────────────────────────────────────

async def filter_search(
    db:           AsyncSession,
    current_user: CurrentUser,
    body:         FilterSearchRequest,
) -> FilterSearchResponse:
    tenant_id  = str(current_user.tenant_id)
    conditions = [
        "q.tenant_id = CAST(:tenant_id AS UUID)",
        "q.is_deleted = FALSE",
    ]
    params: dict[str, Any] = {"tenant_id": tenant_id}

    if body.subject:
        conditions.append("q.subject = :subject")
        params["subject"] = body.subject

    if body.chapter:
        conditions.append("qm.chapter ILIKE :chapter")
        params["chapter"] = f"%{body.chapter}%"

    if body.topic:
        conditions.append("qm.topic ILIKE :topic")
        params["topic"] = f"%{body.topic}%"

    if body.difficulty:
        conditions.append("qm.difficulty = CAST(:difficulty AS difficulty_enum)")
        params["difficulty"] = body.difficulty

    if body.question_type:
        conditions.append("q.question_type = CAST(:question_type AS question_type_enum)")
        params["question_type"] = body.question_type

    if body.exam_name:
        conditions.append("qs.exam_name = CAST(:exam_name AS exam_name_enum)")
        params["exam_name"] = body.exam_name

    if body.has_formula is not None:
        conditions.append("q.has_formula = :has_formula")
        params["has_formula"] = body.has_formula

    if body.has_diagram is not None:
        conditions.append("q.has_diagram = :has_diagram")
        params["has_diagram"] = body.has_diagram

    if body.status:
        conditions.append("q.status = CAST(:status AS question_status_enum)")
        params["status"] = body.status

    where = " AND ".join(conditions)

    # Count total matching rows
    count_row = (
        await db.execute(
            text(f"""
                SELECT COUNT(*) FROM questions q
                LEFT JOIN question_metadata qm ON qm.question_id = q.id
                LEFT JOIN question_sources  qs ON qs.question_id = q.id
                WHERE {where}
            """),
            params,
        )
    ).scalar_one()
    total = int(count_row)

    offset = (body.page - 1) * body.page_size
    rows   = (
        await db.execute(
            text(f"""
                SELECT
                    q.id::text                AS id,
                    q.question_number,
                    q.question_text,
                    q.question_text_latex,
                    q.options,
                    q.question_type::text     AS question_type,
                    q.subject,
                    q.has_formula,
                    q.has_diagram,
                    q.status::text            AS status,
                    qm.chapter,
                    qm.topic,
                    qm.difficulty::text       AS difficulty,
                    qs.exam_name::text        AS exam_name,
                    qs.is_memory_based
                FROM questions q
                LEFT JOIN question_metadata qm ON qm.question_id = q.id
                LEFT JOIN question_sources  qs ON qs.question_id = q.id
                WHERE {where}
                ORDER BY q.created_at DESC
                LIMIT :limit OFFSET :offset
            """),
            {**params, "limit": body.page_size, "offset": offset},
        )
    ).fetchall()

    results     = [_to_result(dict(r._mapping)) for r in rows]
    total_pages = ceil(total / body.page_size) if total > 0 else 1

    logger.info(
        "filter_search tenant=%s total=%d page=%d/%d",
        tenant_id, total, body.page, total_pages,
    )
    return FilterSearchResponse(
        total       = total,
        page        = body.page,
        page_size   = body.page_size,
        total_pages = total_pages,
        results     = results,
    )


# ── Similar question search ───────────────────────────────────────────────────

async def similar_questions(
    db:           AsyncSession,
    current_user: CurrentUser,
    question_id:  UUID,
    limit:        int,
) -> SimilarSearchResponse:
    tenant_id = str(current_user.tenant_id)
    qid_str   = str(question_id)

    # 1. Verify question exists and belongs to tenant
    exists = (
        await db.execute(
            text("""
                SELECT question_text FROM questions
                WHERE id        = CAST(:qid AS UUID)
                  AND tenant_id = CAST(:tid AS UUID)
                  AND is_deleted = FALSE
                LIMIT 1
            """),
            {"qid": qid_str, "tid": tenant_id},
        )
    ).fetchone()

    if not exists:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Question not found")

    # 2. Try to retrieve stored vector from Qdrant
    s      = get_pipeline_settings()
    qdrant = _qdrant_client()
    query_vector: Optional[list[float]] = None

    try:
        points = await qdrant.retrieve(
            collection_name = s.qdrant_collection,
            ids             = [qid_str],
            with_vectors    = True,
        )
        if points and points[0].vector:
            vec = points[0].vector
            # vec may be dict (named vectors) or list — handle both
            query_vector = list(vec.values())[0] if isinstance(vec, dict) else vec  # type: ignore[arg-type]
    except Exception as exc:
        logger.warning("similar_questions qdrant_retrieve_failed=%s — re-embedding", exc)

    # 3. Fall back to re-embedding the question text
    if not query_vector:
        q_text = exists.question_text or ""
        try:
            query_vector = await _embed_text(q_text)
        except openai.OpenAIError as exc:
            logger.error("similar_questions embed_failed=%s", exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Embedding service unavailable — try again shortly.",
            )

    # 4. ANN search, excluding the query question itself
    try:
        hits = await qdrant.search(
            collection_name = s.qdrant_collection,
            query_vector    = query_vector,
            limit           = limit + 1,    # +1 so we can exclude self if returned
            score_threshold = 0.70,
            query_filter    = Filter(
                must=[
                    FieldCondition(key="tenant_id", match=MatchValue(value=tenant_id)),
                ],
                must_not=[
                    FieldCondition(key="question_id", match=MatchValue(value=qid_str)),
                ],
            ),
            with_payload = False,
        )
    except Exception as exc:
        logger.error("similar_questions qdrant_search_failed=%s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Vector search unavailable — try again shortly.",
        )
    finally:
        await qdrant.close()

    # Exclude the query question (double-safety) and cap at limit
    hits = [h for h in hits if str(h.id) != qid_str][:limit]

    if not hits:
        return SimilarSearchResponse(question_id=question_id, total=0, results=[])

    score_map = {str(h.id): h.score for h in hits}
    rows      = await _hydrate(db, list(score_map.keys()), tenant_id)

    results = sorted(
        [_to_result(row, score_map[qid]) for qid, row in rows.items()],
        key=lambda r: r.similarity_score or 0,
        reverse=True,
    )

    logger.info(
        "similar_questions tenant=%s question_id=%s similar_found=%d",
        tenant_id, qid_str, len(results),
    )
    return SimilarSearchResponse(question_id=question_id, total=len(results), results=results)
