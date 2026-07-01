"""
Papers service — raw SQL, no ORM.

Matches actual DB schema (papers table):
    id, tenant_id, title, exam_type, blueprint, seed,
    status, total_questions, total_marks, answer_key_generated,
    solutions_generated, approved_by, approved_at, current_version,
    is_deleted, created_by, created_at, updated_at
"""
from __future__ import annotations

import json
import logging
import random
from datetime import datetime, timezone
from math import ceil
from typing import Any, Optional
from uuid import UUID, uuid4

from fastapi import HTTPException, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.papers.schemas import (
    CreatePaperRequest,
    PaperDetailResponse,
    PaperExportResponse,
    PaperListResponse,
    PaperQuestionIn,
    PaperResponse,
    UpdatePaperRequest,
)
from app.core.security import CurrentUser

logger = logging.getLogger(__name__)

# ── Column lists ──────────────────────────────────────────────────────────────

_PAPER_COLS = """
    p.id, p.tenant_id, p.title,
    p.exam_type::text AS exam_type,
    p.blueprint, p.seed,
    p.status::text AS status,
    p.total_questions, p.total_marks,
    p.answer_key_generated, p.solutions_generated,
    p.current_version,
    p.created_by, p.approved_by, p.approved_at,
    p.created_at, p.updated_at,
    (SELECT COUNT(*) FROM paper_questions pq WHERE pq.paper_id = p.id) AS question_count
"""

_PQ_COLS = """
    pq.id, pq.paper_id, pq.question_id, pq.position,
    pq.marks, pq.negative_marks, pq.section_name,
    q.question_number, q.question_text, q.question_type::text AS question_type,
    q.subject,
    qm.chapter, qm.difficulty::text AS difficulty
"""


def _paper_row(row) -> dict:
    d = dict(row._mapping)
    # blueprint is already a dict from asyncpg; ensure it's serializable
    if isinstance(d.get("blueprint"), str):
        d["blueprint"] = json.loads(d["blueprint"])
    return d


async def _get_paper_or_404(db: AsyncSession, paper_id: UUID) -> dict:
    row = (await db.execute(
        text(f"SELECT {_PAPER_COLS} FROM papers p WHERE p.id = CAST(:pid AS UUID) AND p.is_deleted = FALSE"),
        {"pid": str(paper_id)},
    )).fetchone()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found")
    return _paper_row(row)


# ── CRUD ──────────────────────────────────────────────────────────────────────

async def create_paper(
    db:           AsyncSession,
    current_user: CurrentUser,
    body:         CreatePaperRequest,
) -> PaperDetailResponse:
    paper_id = uuid4()
    seed     = body.seed or random.randint(1, 2**31 - 1)

    # SUPER_ADMIN has no tenant_id — use a system tenant or raise
    tenant_id = current_user.tenant_id
    if tenant_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="SUPER_ADMIN must act as a specific tenant to create papers. Use a COACHING_ADMIN or TEACHER token.",
        )

    await db.execute(
        text("""
            INSERT INTO papers
                (id, tenant_id, title, exam_type, blueprint, seed, status, created_by)
            VALUES
                (CAST(:id AS UUID), CAST(:tid AS UUID), :title,
                 CAST(:exam_type AS exam_name_enum),
                 CAST(:blueprint AS jsonb), :seed, 'DRAFT',
                 CAST(:created_by AS UUID))
        """),
        {
            "id":        str(paper_id),
            "tid":       str(tenant_id),
            "title":     body.title,
            "exam_type": body.exam_type,
            "blueprint": json.dumps(body.blueprint),
            "seed":      seed,
            "created_by": str(current_user.user_id),
        },
    )
    paper = await _get_paper_or_404(db, paper_id)
    logger.info("create_paper id=%s tenant=%s", paper_id, tenant_id)
    return PaperDetailResponse(**paper, questions=[])


async def list_papers(
    db:              AsyncSession,
    page:            int,
    page_size:       int,
    status_filter:   Optional[str],
    exam_type_filter: Optional[str],
) -> PaperListResponse:
    conditions = ["p.is_deleted = FALSE"]
    params: dict = {}

    if status_filter:
        conditions.append("p.status = CAST(:status AS paper_status_enum)")
        params["status"] = status_filter
    if exam_type_filter:
        conditions.append("p.exam_type = CAST(:exam_type AS exam_name_enum)")
        params["exam_type"] = exam_type_filter

    where = " AND ".join(conditions)
    total = (await db.execute(
        text(f"SELECT COUNT(*) FROM papers p WHERE {where}"), params
    )).scalar_one()

    offset = (page - 1) * page_size
    rows = (await db.execute(
        text(f"""
            SELECT {_PAPER_COLS}
            FROM papers p
            WHERE {where}
            ORDER BY p.created_at DESC
            LIMIT :lim OFFSET :off
        """),
        {**params, "lim": page_size, "off": offset},
    )).fetchall()

    return PaperListResponse(
        items     = [PaperResponse(**_paper_row(r)) for r in rows],
        total     = int(total),
        page      = page,
        page_size = page_size,
        pages     = ceil(int(total) / page_size) if total else 1,
    )


async def get_paper(db: AsyncSession, paper_id: UUID) -> PaperDetailResponse:
    paper = await _get_paper_or_404(db, paper_id)

    pq_rows = (await db.execute(
        text(f"""
            SELECT {_PQ_COLS}
            FROM paper_questions pq
            JOIN questions q ON q.id = pq.question_id
            LEFT JOIN question_metadata qm ON qm.question_id = q.id
            WHERE pq.paper_id = CAST(:pid AS UUID)
            ORDER BY pq.position ASC
        """),
        {"pid": str(paper_id)},
    )).fetchall()

    from app.api.v1.papers.schemas import PaperQuestionResponse
    questions = [PaperQuestionResponse(**dict(r._mapping)) for r in pq_rows]
    return PaperDetailResponse(**paper, questions=questions)


async def update_paper(
    db:           AsyncSession,
    paper_id:     UUID,
    body:         UpdatePaperRequest,
    current_user: CurrentUser,
) -> PaperDetailResponse:
    await _get_paper_or_404(db, paper_id)

    updates: list[str] = []
    params: dict = {"pid": str(paper_id)}

    if body.title is not None:
        updates.append("title = :title"); params["title"] = body.title
    if body.blueprint is not None:
        updates.append("blueprint = CAST(:bp AS jsonb)"); params["bp"] = json.dumps(body.blueprint)
    if body.status is not None:
        updates.append("status = CAST(:status AS paper_status_enum)"); params["status"] = body.status
        if body.status == "APPROVED":
            updates.append("approved_by = CAST(:approver AS UUID)")
            updates.append("approved_at = NOW()")
            params["approver"] = str(current_user.user_id)

    if not updates:
        return await get_paper(db, paper_id)

    await db.execute(
        text(f"UPDATE papers SET {', '.join(updates)} WHERE id = CAST(:pid AS UUID)"),
        params,
    )
    logger.info("update_paper id=%s by=%s", paper_id, current_user.user_id)
    return await get_paper(db, paper_id)


async def delete_paper(db: AsyncSession, paper_id: UUID) -> None:
    await _get_paper_or_404(db, paper_id)
    await db.execute(
        text("UPDATE papers SET is_deleted = TRUE WHERE id = CAST(:pid AS UUID)"),
        {"pid": str(paper_id)},
    )
    logger.info("soft_delete_paper id=%s", paper_id)


# ── Paper questions ───────────────────────────────────────────────────────────

async def add_question(
    db:       AsyncSession,
    paper_id: UUID,
    body:     PaperQuestionIn,
) -> PaperDetailResponse:
    await _get_paper_or_404(db, paper_id)

    q_row = (await db.execute(
        text("""
            SELECT id FROM questions
            WHERE id = CAST(:qid AS UUID) AND status = 'APPROVED' AND is_deleted = FALSE
        """),
        {"qid": str(body.question_id)},
    )).fetchone()
    if not q_row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Question not found or not APPROVED",
        )

    # Shift existing positions down to make room
    await db.execute(
        text("""
            UPDATE paper_questions
            SET position = position + 1
            WHERE paper_id = CAST(:pid AS UUID) AND position >= :pos
        """),
        {"pid": str(paper_id), "pos": body.position},
    )
    await db.execute(
        text("""
            INSERT INTO paper_questions
                (id, paper_id, question_id, position, marks, negative_marks, section_name)
            VALUES
                (gen_random_uuid(), CAST(:pid AS UUID), CAST(:qid AS UUID),
                 :pos, :marks, :neg, :section)
        """),
        {
            "pid":     str(paper_id),
            "qid":     str(body.question_id),
            "pos":     body.position,
            "marks":   body.marks,
            "neg":     body.negative_marks,
            "section": body.section_name,
        },
    )

    # Update denormalized total_questions
    await db.execute(
        text("""
            UPDATE papers SET total_questions =
                (SELECT COUNT(*) FROM paper_questions WHERE paper_id = CAST(:pid AS UUID))
            WHERE id = CAST(:pid AS UUID)
        """),
        {"pid": str(paper_id)},
    )

    logger.info("add_question paper=%s question=%s", paper_id, body.question_id)
    return await get_paper(db, paper_id)


async def remove_question(
    db:                AsyncSession,
    paper_id:          UUID,
    paper_question_id: UUID,
) -> PaperDetailResponse:
    await _get_paper_or_404(db, paper_id)
    await db.execute(
        text("DELETE FROM paper_questions WHERE id = CAST(:pqid AS UUID) AND paper_id = CAST(:pid AS UUID)"),
        {"pqid": str(paper_question_id), "pid": str(paper_id)},
    )
    await db.execute(
        text("""
            UPDATE papers SET total_questions =
                (SELECT COUNT(*) FROM paper_questions WHERE paper_id = CAST(:pid AS UUID))
            WHERE id = CAST(:pid AS UUID)
        """),
        {"pid": str(paper_id)},
    )
    logger.info("remove_question pq=%s paper=%s", paper_question_id, paper_id)
    return await get_paper(db, paper_id)


async def reorder_questions(
    db:       AsyncSession,
    paper_id: UUID,
    order:    list[dict],
) -> PaperDetailResponse:
    await _get_paper_or_404(db, paper_id)
    for entry in order:
        await db.execute(
            text("UPDATE paper_questions SET position = :pos WHERE id = CAST(:pqid AS UUID) AND paper_id = CAST(:pid AS UUID)"),
            {"pos": entry["position"], "pqid": entry["paper_question_id"], "pid": str(paper_id)},
        )
    return await get_paper(db, paper_id)


# ── Export ────────────────────────────────────────────────────────────────────

async def export_paper(db: AsyncSession, paper_id: UUID) -> PaperExportResponse:
    detail = await get_paper(db, paper_id)
    if detail.status not in ("APPROVED", "EXPORTED"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Only APPROVED papers can be exported. Current status: {detail.status}",
        )

    await db.execute(
        text("UPDATE papers SET status = 'APPROVED', updated_at = NOW() WHERE id = CAST(:pid AS UUID)"),
        {"pid": str(paper_id)},
    )

    now = datetime.now(timezone.utc)
    export_payload: Any = {
        "paper":       detail.model_dump(mode="json"),
        "questions":   [q.model_dump(mode="json") for q in detail.questions],
        "exported_at": now.isoformat(),
    }

    logger.info("export_paper id=%s questions=%d", paper_id, len(detail.questions))
    return PaperExportResponse(
        paper_id    = paper_id,
        title       = detail.title,
        exported_at = now,
        format      = "json",
        data        = export_payload,
    )
