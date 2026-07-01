"""
Questions service layer.

All database access uses raw SQL via SQLAlchemy text().
RLS is active on every session — cross-tenant access is impossible.
This module never calls session.commit() or session.rollback().
"""
from __future__ import annotations

import json
import logging
from typing import Any, Optional
from uuid import UUID

from fastapi import HTTPException, status as http_status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.questions.schemas import (
    AnswerKeyResponse,
    DiagramResponse,
    PageParams,
    PaginatedResponse,
    QuestionDetailResponse,
    QuestionListItem,
    QuestionMetadataResponse,
    QuestionSortBy,
    QuestionSourceResponse,
    QuestionVersionResponse,
    RejectQuestionRequest,
    SolutionResponse,
    UpdateQuestionRequest,
)
from app.core.security import CurrentUser

logger = logging.getLogger(__name__)

_SORT_MAP: dict[str, str] = {
    QuestionSortBy.CREATED_AT: "q.created_at DESC",
    QuestionSortBy.CONFIDENCE: "qm.question_confidence DESC NULLS LAST",
    QuestionSortBy.EXAM_YEAR:  "qs.exam_year DESC NULLS LAST",
}


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _row(r) -> dict:
    return dict(r._mapping)


def _paginate(rows: list, pagination: PageParams) -> dict:
    total = rows[0].total_count if rows else 0
    return {
        "total":     total,
        "page":      pagination.page,
        "page_size": pagination.page_size,
        "pages":     max(1, -(-total // pagination.page_size)),
    }


def _serialize_for_jsonb(obj: dict) -> str:
    return json.dumps(obj, default=str)


async def _fetch_question_row(session: AsyncSession, question_id: UUID) -> dict:
    """Fetch question + metadata + source in one query. Raises 404 if not found."""
    result = await session.execute(
        text("""
            SELECT
                q.id, q.question_text, q.question_text_latex, q.options,
                q.question_type, q.subject, q.status, q.has_diagram, q.has_formula,
                q.is_official_pyq, q.is_ai_generated, q.language_code,
                q.current_version, q.page_number, q.created_by, q.created_at, q.updated_at,
                qm.chapter, qm.topic, qm.difficulty, qm.syllabus_chapter_id,
                qm.topic_confidence, qm.chapter_confidence, qm.difficulty_confidence,
                qm.formula_confidence, qm.diagram_confidence, qm.diagram_link_confidence,
                qm.answer_mapping_confidence, qm.solution_mapping_confidence,
                qm.question_confidence, qm.source_page_quality_score, qm.routing_decision,
                qs.source_type, qs.exam_name, qs.exam_year, qs.exam_paper,
                qs.source_institute,
                qs.is_official_pyq   AS source_is_official_pyq,
                qs.is_memory_based, qs.is_superseded, qs.canonical_pyq_id
            FROM questions q
            LEFT JOIN question_metadata qm ON qm.question_id = q.id
            LEFT JOIN question_sources  qs ON qs.question_id = q.id
            WHERE q.id = :question_id AND q.is_deleted = FALSE
        """),
        {"question_id": str(question_id)},
    )
    row = result.fetchone()
    if row is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Question {question_id} not found",
        )
    return _row(row)


async def _build_question_detail(
    session:     AsyncSession,
    question_id: UUID,
    base_data:   dict,
) -> QuestionDetailResponse:
    """Assemble QuestionDetailResponse from four targeted queries."""
    # Answer key
    ak_result = await session.execute(
        text("SELECT correct_options, integer_answer, is_verified, verified_at FROM answer_keys WHERE question_id = :qid"),
        {"qid": str(question_id)},
    )
    ak_row     = ak_result.fetchone()
    answer_key = AnswerKeyResponse.model_validate(_row(ak_row)) if ak_row else None

    # Solution
    sol_result = await session.execute(
        text("SELECT solution_text, solution_text_latex, steps, source FROM solutions WHERE question_id = :qid"),
        {"qid": str(question_id)},
    )
    sol_row  = sol_result.fetchone()
    solution = SolutionResponse.model_validate(_row(sol_row)) if sol_row else None

    # Diagrams
    diag_result = await session.execute(
        text("""
            SELECT id, storage_path, diagram_type, page_number, bounding_box, link_confidence
            FROM diagrams WHERE question_id = :qid AND is_deleted = FALSE
            ORDER BY page_number ASC NULLS LAST
        """),
        {"qid": str(question_id)},
    )
    diagrams = [DiagramResponse.model_validate(_row(r)) for r in diag_result.fetchall()]

    # Metadata sub-object
    metadata = None
    if base_data.get("chapter") is not None or base_data.get("question_confidence") is not None:
        metadata = QuestionMetadataResponse.model_validate({
            "chapter":                     base_data.get("chapter"),
            "topic":                       base_data.get("topic"),
            "difficulty":                  base_data.get("difficulty"),
            "syllabus_chapter_id":         base_data.get("syllabus_chapter_id"),
            "topic_confidence":            base_data.get("topic_confidence") or 0.0,
            "chapter_confidence":          base_data.get("chapter_confidence") or 0.0,
            "difficulty_confidence":       base_data.get("difficulty_confidence") or 0.0,
            "formula_confidence":          base_data.get("formula_confidence") or 0.0,
            "diagram_confidence":          base_data.get("diagram_confidence") or 0.0,
            "diagram_link_confidence":     base_data.get("diagram_link_confidence") or 0.0,
            "answer_mapping_confidence":   base_data.get("answer_mapping_confidence") or 0.0,
            "solution_mapping_confidence": base_data.get("solution_mapping_confidence") or 0.0,
            "question_confidence":         base_data.get("question_confidence") or 0.0,
            "source_page_quality_score":   base_data.get("source_page_quality_score"),
            "routing_decision":            base_data.get("routing_decision"),
        })

    # Source sub-object
    source = None
    if base_data.get("source_type") is not None:
        source = QuestionSourceResponse.model_validate({
            "source_type":      base_data["source_type"],
            "exam_name":        base_data["exam_name"],
            "exam_year":        base_data.get("exam_year"),
            "exam_paper":       base_data.get("exam_paper"),
            "source_institute": base_data.get("source_institute"),
            "is_official_pyq":  base_data.get("source_is_official_pyq", False),
            "is_memory_based":  base_data.get("is_memory_based", False),
            "is_superseded":    base_data.get("is_superseded", False),
            "canonical_pyq_id": base_data.get("canonical_pyq_id"),
        })

    return QuestionDetailResponse.model_validate({
        "id":                  base_data["id"],
        "question_text":       base_data["question_text"],
        "question_text_latex": base_data.get("question_text_latex"),
        "options":             base_data.get("options"),
        "question_type":       base_data["question_type"],
        "subject":             base_data["subject"],
        "status":              base_data["status"],
        "has_diagram":         base_data["has_diagram"],
        "has_formula":         base_data["has_formula"],
        "is_official_pyq":     base_data["is_official_pyq"],
        "is_ai_generated":     base_data["is_ai_generated"],
        "language_code":       base_data["language_code"],
        "current_version":     base_data["current_version"],
        "page_number":         base_data.get("page_number"),
        "created_by":          base_data["created_by"],
        "created_at":          base_data["created_at"],
        "updated_at":          base_data["updated_at"],
        "metadata":            metadata,
        "source":              source,
        "answer_key":          answer_key,
        "solution":            solution,
        "diagrams":            diagrams,
    })


async def _insert_question_version(
    session:             AsyncSession,
    question_id:         UUID,
    tenant_id:           Optional[UUID],
    version_number:      int,
    question_text:       str,
    question_text_latex: Optional[str],
    options:             Optional[Any],
    status:              str,
    change_reason:       Optional[str],
    changed_by:          UUID,
    snapshot:            dict,
) -> None:
    await session.execute(
        text("""
            INSERT INTO question_versions (
                question_id, tenant_id, version_number,
                question_text, question_text_latex, options,
                status, full_snapshot, change_reason, changed_by, changed_at
            ) VALUES (
                :question_id, :tenant_id, :version_number,
                :question_text, :question_text_latex, :options::jsonb,
                CAST(:status AS question_status_enum),
                :full_snapshot::jsonb, :change_reason, :changed_by, NOW()
            )
        """),
        {
            "question_id":         str(question_id),
            "tenant_id":           str(tenant_id) if tenant_id else None,
            "version_number":      version_number,
            "question_text":       question_text,
            "question_text_latex": question_text_latex,
            "options":             json.dumps(options) if options is not None else "null",
            "status":              status,
            "full_snapshot":       _serialize_for_jsonb(snapshot),
            "change_reason":       change_reason,
            "changed_by":          str(changed_by),
        },
    )


# ---------------------------------------------------------------------------
# list_questions
# ---------------------------------------------------------------------------

async def list_questions(
    session:         AsyncSession,
    pagination:      PageParams,
    search:          Optional[str]      = None,
    status_filter:   Optional[str]      = None,
    subject:         Optional[str]      = None,
    question_type:   Optional[str]      = None,
    difficulty:      Optional[str]      = None,
    exam_name:       Optional[str]      = None,
    exam_year:       Optional[int]      = None,
    is_official_pyq: Optional[bool]     = None,
    is_ai_generated: Optional[bool]     = None,
    chapter_id:      Optional[UUID]     = None,
    sort_by:         QuestionSortBy     = QuestionSortBy.CREATED_AT,
) -> PaginatedResponse[QuestionListItem]:
    conditions: list[str] = ["q.is_deleted = FALSE"]
    params: dict = {"limit": pagination.limit, "offset": pagination.offset}

    if search:
        conditions.append("q.question_text ILIKE :search")
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params["search"] = f"%{escaped}%"

    if status_filter:
        conditions.append("q.status = CAST(:status AS question_status_enum)")
        params["status"] = status_filter

    if subject:
        conditions.append("q.subject ILIKE :subject")
        params["subject"] = f"%{subject}%"

    if question_type:
        conditions.append("q.question_type = CAST(:question_type AS question_type_enum)")
        params["question_type"] = question_type

    if difficulty:
        conditions.append("qm.difficulty = CAST(:difficulty AS difficulty_enum)")
        params["difficulty"] = difficulty

    if exam_name:
        conditions.append("qs.exam_name = CAST(:exam_name AS exam_name_enum)")
        params["exam_name"] = exam_name

    if exam_year is not None:
        conditions.append("qs.exam_year = :exam_year")
        params["exam_year"] = exam_year

    if is_official_pyq is not None:
        conditions.append("q.is_official_pyq = :is_official_pyq")
        params["is_official_pyq"] = is_official_pyq

    if is_ai_generated is not None:
        conditions.append("q.is_ai_generated = :is_ai_generated")
        params["is_ai_generated"] = is_ai_generated

    if chapter_id is not None:
        conditions.append("qm.syllabus_chapter_id = :chapter_id::uuid")
        params["chapter_id"] = str(chapter_id)

    where        = "WHERE " + " AND ".join(conditions)
    order_clause = _SORT_MAP.get(sort_by, "q.created_at DESC")

    result = await session.execute(
        text(f"""
            SELECT
                q.id,
                LEFT(q.question_text, 250) AS question_text_preview,
                q.question_type, q.subject, q.status, q.has_diagram, q.has_formula,
                q.is_official_pyq, q.is_ai_generated, q.current_version, q.created_at,
                qm.chapter, qm.topic, qm.difficulty, qm.question_confidence,
                qs.exam_name, qs.exam_year, qs.source_type,
                COUNT(*) OVER () AS total_count
            FROM questions q
            LEFT JOIN question_metadata qm ON qm.question_id = q.id
            LEFT JOIN question_sources  qs ON qs.question_id = q.id
            {where}
            ORDER BY {order_clause}
            LIMIT :limit OFFSET :offset
        """),
        params,
    )

    rows  = result.fetchall()
    items = [QuestionListItem.model_validate(_row(r)) for r in rows]
    return PaginatedResponse[QuestionListItem](items=items, **_paginate(rows, pagination))


# ---------------------------------------------------------------------------
# get_question
# ---------------------------------------------------------------------------

async def get_question(
    session:     AsyncSession,
    question_id: UUID,
) -> QuestionDetailResponse:
    base_data = await _fetch_question_row(session, question_id)
    return await _build_question_detail(session, question_id, base_data)


# ---------------------------------------------------------------------------
# update_question
# ---------------------------------------------------------------------------

async def update_question(
    session:      AsyncSession,
    current_user: CurrentUser,
    question_id:  UUID,
    request:      UpdateQuestionRequest,
) -> QuestionDetailResponse:
    fields_set      = request.model_fields_set
    content_fields  = {"question_text", "question_text_latex", "options"} & fields_set
    metadata_fields = {"chapter", "topic", "difficulty"} & fields_set

    if not content_fields and not metadata_fields:
        raise HTTPException(http_status.HTTP_400_BAD_REQUEST, "At least one field must be provided to update")

    current_data = await _fetch_question_row(session, question_id)

    if content_fields and current_data["status"] != "PENDING_REVIEW":
        raise HTTPException(
            http_status.HTTP_409_CONFLICT,
            f"Question content can only be updated when status is PENDING_REVIEW. "
            f"Current status: '{current_data['status']}'. Reject the question first.",
        )

    new_version = current_data["current_version"]

    # Update questions table (content)
    if content_fields:
        set_clauses: list[str] = ["updated_at = NOW()", "current_version = current_version + 1"]
        update_params: dict    = {"question_id": str(question_id)}

        if "question_text" in content_fields:
            set_clauses.append("question_text = :question_text")
            update_params["question_text"] = request.question_text

        if "question_text_latex" in content_fields:
            set_clauses.append("question_text_latex = :question_text_latex")
            update_params["question_text_latex"] = request.question_text_latex

        if "options" in content_fields:
            set_clauses.append("options = :options::jsonb")
            update_params["options"] = json.dumps(request.options) if request.options is not None else "null"

        q_result = await session.execute(
            text(f"""
                UPDATE questions SET {', '.join(set_clauses)}
                WHERE id = :question_id AND is_deleted = FALSE
                RETURNING current_version
            """),
            update_params,
        )
        row = q_result.fetchone()
        if row is None:
            raise HTTPException(http_status.HTTP_404_NOT_FOUND, f"Question {question_id} not found")
        new_version = row.current_version

    # Update question_metadata (metadata)
    if metadata_fields:
        meta_set: list[str]  = ["updated_at = NOW()"]
        meta_params: dict    = {"question_id": str(question_id)}

        if "chapter" in metadata_fields:
            meta_set.append("chapter = :chapter")
            meta_params["chapter"] = request.chapter

        if "topic" in metadata_fields:
            meta_set.append("topic = :topic")
            meta_params["topic"] = request.topic

        if "difficulty" in metadata_fields:
            meta_set.append("difficulty = CAST(:difficulty AS difficulty_enum)")
            meta_params["difficulty"] = request.difficulty

        await session.execute(
            text(f"UPDATE question_metadata SET {', '.join(meta_set)} WHERE question_id = :question_id"),
            meta_params,
        )

    updated_data = await _fetch_question_row(session, question_id)
    snapshot     = {"version": new_version, "question": {k: str(v) if not isinstance(v, (str, int, float, bool, list, dict, type(None))) else v for k, v in updated_data.items()}}

    await _insert_question_version(
        session=session, question_id=question_id, tenant_id=current_user.tenant_id,
        version_number=new_version, question_text=updated_data["question_text"],
        question_text_latex=updated_data.get("question_text_latex"),
        options=updated_data.get("options"), status=updated_data["status"],
        change_reason=request.change_reason or "Content/metadata update",
        changed_by=current_user.user_id, snapshot=snapshot,
    )

    logger.info("Question %s updated to v%d by user %s", question_id, new_version, current_user.user_id)
    return await _build_question_detail(session, question_id, updated_data)


# ---------------------------------------------------------------------------
# approve_question
# ---------------------------------------------------------------------------

async def approve_question(
    session:      AsyncSession,
    current_user: CurrentUser,
    question_id:  UUID,
) -> QuestionDetailResponse:
    result = await session.execute(
        text("""
            UPDATE questions
            SET status = 'APPROVED', updated_at = NOW(), current_version = current_version + 1
            WHERE id = :question_id AND status = 'PENDING_REVIEW' AND is_deleted = FALSE
            RETURNING current_version, question_text, question_text_latex, options
        """),
        {"question_id": str(question_id)},
    )
    row = result.fetchone()

    if row is None:
        check = await session.execute(
            text("SELECT status FROM questions WHERE id = :id AND is_deleted = FALSE"),
            {"id": str(question_id)},
        )
        existing = check.fetchone()
        if existing is None:
            raise HTTPException(http_status.HTTP_404_NOT_FOUND, f"Question {question_id} not found")
        raise HTTPException(
            http_status.HTTP_409_CONFLICT,
            f"Question cannot be approved — current status is '{existing.status}'. "
            "Only PENDING_REVIEW questions can be approved.",
        )

    new_version = row.current_version
    await _insert_question_version(
        session=session, question_id=question_id, tenant_id=current_user.tenant_id,
        version_number=new_version, question_text=row.question_text,
        question_text_latex=row.question_text_latex, options=row.options,
        status="APPROVED", change_reason="Approved", changed_by=current_user.user_id,
        snapshot={"version": new_version, "status": "APPROVED"},
    )

    logger.info("Question %s approved (v%d) by user %s", question_id, new_version, current_user.user_id)
    updated_data = await _fetch_question_row(session, question_id)
    return await _build_question_detail(session, question_id, updated_data)


# ---------------------------------------------------------------------------
# reject_question
# ---------------------------------------------------------------------------

async def reject_question(
    session:      AsyncSession,
    current_user: CurrentUser,
    question_id:  UUID,
    request:      RejectQuestionRequest,
) -> QuestionDetailResponse:
    result = await session.execute(
        text("""
            UPDATE questions
            SET status = 'REJECTED', updated_at = NOW(), current_version = current_version + 1
            WHERE id = :question_id AND status = 'PENDING_REVIEW' AND is_deleted = FALSE
            RETURNING current_version, question_text, question_text_latex, options
        """),
        {"question_id": str(question_id)},
    )
    row = result.fetchone()

    if row is None:
        check = await session.execute(
            text("SELECT status FROM questions WHERE id = :id AND is_deleted = FALSE"),
            {"id": str(question_id)},
        )
        existing = check.fetchone()
        if existing is None:
            raise HTTPException(http_status.HTTP_404_NOT_FOUND, f"Question {question_id} not found")
        raise HTTPException(
            http_status.HTTP_409_CONFLICT,
            f"Question cannot be rejected — current status is '{existing.status}'. "
            "Only PENDING_REVIEW questions can be rejected.",
        )

    new_version = row.current_version
    await _insert_question_version(
        session=session, question_id=question_id, tenant_id=current_user.tenant_id,
        version_number=new_version, question_text=row.question_text,
        question_text_latex=row.question_text_latex, options=row.options,
        status="REJECTED", change_reason=f"Rejected: {request.reason}",
        changed_by=current_user.user_id,
        snapshot={"version": new_version, "status": "REJECTED", "rejection_reason": request.reason},
    )

    logger.info("Question %s rejected (v%d) by user %s", question_id, new_version, current_user.user_id)
    updated_data = await _fetch_question_row(session, question_id)
    return await _build_question_detail(session, question_id, updated_data)


# ---------------------------------------------------------------------------
# list_question_versions
# ---------------------------------------------------------------------------

async def list_question_versions(
    session:     AsyncSession,
    question_id: UUID,
    pagination:  PageParams,
) -> PaginatedResponse[QuestionVersionResponse]:
    check = await session.execute(
        text("SELECT id FROM questions WHERE id = :id AND is_deleted = FALSE"),
        {"id": str(question_id)},
    )
    if check.fetchone() is None:
        raise HTTPException(http_status.HTTP_404_NOT_FOUND, f"Question {question_id} not found")

    result = await session.execute(
        text("""
            SELECT
                id, version_number, question_text, status,
                change_reason, changed_by, changed_at,
                COUNT(*) OVER () AS total_count
            FROM question_versions
            WHERE question_id = :question_id
            ORDER BY version_number ASC
            LIMIT :limit OFFSET :offset
        """),
        {"question_id": str(question_id), "limit": pagination.limit, "offset": pagination.offset},
    )

    rows  = result.fetchall()
    items = [QuestionVersionResponse.model_validate(_row(r)) for r in rows]
    return PaginatedResponse[QuestionVersionResponse](items=items, **_paginate(rows, pagination))
