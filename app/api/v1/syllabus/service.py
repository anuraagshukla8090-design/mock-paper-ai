"""
Syllabus service — raw SQL, no ORM.

Matches actual DB schema:
  syllabus_versions: id, tenant_id, exam_name, subject, version_name,
                     effective_from, effective_to, is_current, change_notes,
                     is_deleted, created_by, created_at, updated_at
  syllabus_chapters: id, tenant_id, syllabus_version_id, exam_name, subject,
                     chapter_name, sequence_order, chapter_code, topics,
                     is_deleted, created_at, updated_at
"""
from __future__ import annotations

import logging
from math import ceil
from typing import Optional
from uuid import UUID, uuid4

from fastapi import HTTPException, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.syllabus.schemas import (
    CreateChapterRequest,
    CreateSyllabusVersionRequest,
    LinkQuestionRequest,
    LinkQuestionResponse,
    SyllabusChapterListResponse,
    SyllabusChapterResponse,
    SyllabusVersionListResponse,
    SyllabusVersionResponse,
    UpdateChapterRequest,
    UpdateSyllabusVersionRequest,
)
from app.core.security import CurrentUser

logger = logging.getLogger(__name__)


# ── SQL column lists ──────────────────────────────────────────────────────────

_VERSION_COLS = """
    sv.id, sv.tenant_id, sv.exam_name::text AS exam_name, sv.subject,
    sv.version_name, sv.effective_from, sv.effective_to,
    sv.is_current, sv.change_notes, sv.created_by, sv.created_at, sv.updated_at,
    (SELECT COUNT(*) FROM syllabus_chapters sc
     WHERE sc.syllabus_version_id = sv.id AND sc.is_deleted = FALSE) AS chapter_count
"""

_CHAPTER_COLS = """
    sc.id, sc.syllabus_version_id, sc.tenant_id,
    sc.exam_name::text AS exam_name, sc.subject,
    sc.chapter_name, sc.sequence_order, sc.chapter_code, sc.topics,
    sc.created_at, sc.updated_at,
    (SELECT COUNT(*) FROM question_metadata qm
     WHERE qm.syllabus_chapter_id = sc.id) AS question_count
"""


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _get_version_or_404(db: AsyncSession, version_id: UUID) -> dict:
    row = (await db.execute(
        text(f"SELECT {_VERSION_COLS} FROM syllabus_versions sv WHERE sv.id = CAST(:vid AS UUID) AND sv.is_deleted = FALSE"),
        {"vid": str(version_id)},
    )).fetchone()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Syllabus version not found")
    return dict(row._mapping)


async def _get_chapter_or_404(db: AsyncSession, chapter_id: UUID) -> dict:
    row = (await db.execute(
        text(f"SELECT {_CHAPTER_COLS} FROM syllabus_chapters sc WHERE sc.id = CAST(:cid AS UUID) AND sc.is_deleted = FALSE"),
        {"cid": str(chapter_id)},
    )).fetchone()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chapter not found")
    return dict(row._mapping)


def _row_to_version(row: dict) -> SyllabusVersionResponse:
    """Map DB row dict → SyllabusVersionResponse, tolerating schema drift."""
    return SyllabusVersionResponse(
        id             = row["id"],
        tenant_id      = row["tenant_id"],
        exam_name      = row["exam_name"],
        subject        = row.get("subject", ""),
        version_name   = row["version_name"],
        effective_from = row.get("effective_from"),
        effective_to   = row.get("effective_to"),
        is_current     = row.get("is_current", False),
        change_notes   = row.get("change_notes"),
        chapter_count  = int(row.get("chapter_count", 0)),
        created_by     = row.get("created_by"),
        created_at     = row["created_at"],
        updated_at     = row.get("updated_at"),
    )


def _row_to_chapter(row: dict) -> SyllabusChapterResponse:
    return SyllabusChapterResponse(
        id                  = row["id"],
        syllabus_version_id = row["syllabus_version_id"],
        tenant_id           = row["tenant_id"],
        exam_name           = row.get("exam_name", ""),
        subject             = row.get("subject", ""),
        chapter_name        = row["chapter_name"],
        sequence_order      = row.get("sequence_order", 0),
        chapter_code        = row.get("chapter_code"),
        topics              = row.get("topics", []),
        question_count      = int(row.get("question_count", 0)),
        created_at          = row["created_at"],
        updated_at          = row.get("updated_at"),
    )


# ── Syllabus Versions ─────────────────────────────────────────────────────────

async def create_version(
    db:           AsyncSession,
    current_user: CurrentUser,
    body:         CreateSyllabusVersionRequest,
) -> SyllabusVersionResponse:
    vid = uuid4()
    await db.execute(
        text("""
            INSERT INTO syllabus_versions
                (id, tenant_id, exam_name, subject, version_name,
                 effective_from, effective_to, is_current, change_notes, created_by)
            VALUES
                (CAST(:id AS UUID), CAST(:tid AS UUID),
                 CAST(:exam AS exam_name_enum), :subject, :name,
                 CAST(:eff_from AS date),
                 CAST(:eff_to AS date),
                 :is_current, :notes, CAST(:by AS UUID))
        """),
        {
            "id":        str(vid),
            "tid":       str(current_user.tenant_id) if current_user.tenant_id else None,
            "exam":      body.exam_name,
            "subject":   body.subject,
            "name":      body.version_name,
            "eff_from":  str(body.effective_from) if hasattr(body, "effective_from") and body.effective_from else "2024-01-01",
            "eff_to":    str(body.effective_to)   if hasattr(body, "effective_to")   and body.effective_to   else None,
            "is_current": getattr(body, "is_current", False),
            "notes":     getattr(body, "change_notes", None),
            "by":        str(current_user.user_id),
        },
    )
    version = await _get_version_or_404(db, vid)
    logger.info("create_version id=%s tenant=%s", vid, current_user.tenant_id)
    return _row_to_version(version)


async def list_versions(
    db:         AsyncSession,
    page:       int,
    page_size:  int,
    is_current: Optional[bool],
) -> SyllabusVersionListResponse:
    where  = "sv.is_deleted = FALSE"
    params: dict = {}
    if is_current is not None:
        where += " AND sv.is_current = :is_current"
        params["is_current"] = is_current

    total = (await db.execute(
        text(f"SELECT COUNT(*) FROM syllabus_versions sv WHERE {where}"), params
    )).scalar_one()

    offset = (page - 1) * page_size
    rows   = (await db.execute(
        text(f"SELECT {_VERSION_COLS} FROM syllabus_versions sv WHERE {where} ORDER BY sv.created_at DESC LIMIT :lim OFFSET :off"),
        {**params, "lim": page_size, "off": offset},
    )).fetchall()

    return SyllabusVersionListResponse(
        items     = [_row_to_version(dict(r._mapping)) for r in rows],
        total     = int(total),
        page      = page,
        page_size = page_size,
        pages     = ceil(int(total) / page_size) if total else 1,
    )


async def get_version(db: AsyncSession, version_id: UUID) -> SyllabusVersionResponse:
    return _row_to_version(await _get_version_or_404(db, version_id))


async def update_version(
    db:         AsyncSession,
    version_id: UUID,
    body:       UpdateSyllabusVersionRequest,
    current_user: CurrentUser,
) -> SyllabusVersionResponse:
    sets, params = [], {"vid": str(version_id)}
    if body.version_name is not None:
        sets.append("version_name = :name"); params["name"] = body.version_name
    if hasattr(body, "change_notes") and body.change_notes is not None:
        sets.append("change_notes = :notes"); params["notes"] = body.change_notes
    if hasattr(body, "is_current") and body.is_current is not None:
        sets.append("is_current = :is_current"); params["is_current"] = body.is_current
    if hasattr(body, "effective_to") and body.effective_to is not None:
        sets.append("effective_to = CAST(:eff_to AS date)"); params["eff_to"] = str(body.effective_to)
    if not sets:
        return _row_to_version(await _get_version_or_404(db, version_id))
    await db.execute(
        text(f"UPDATE syllabus_versions SET {', '.join(sets)} WHERE id = CAST(:vid AS UUID)"),
        params,
    )
    return _row_to_version(await _get_version_or_404(db, version_id))


# ── Syllabus Chapters ─────────────────────────────────────────────────────────

async def create_chapter(
    db:           AsyncSession,
    version_id:   UUID,
    current_user: CurrentUser,
    body:         CreateChapterRequest,
) -> SyllabusChapterResponse:
    # Get version to copy exam_name/tenant_id
    version = await _get_version_or_404(db, version_id)
    cid = uuid4()
    await db.execute(
        text("""
            INSERT INTO syllabus_chapters
                (id, tenant_id, syllabus_version_id, exam_name, subject,
                 chapter_name, sequence_order, chapter_code, topics)
            VALUES
                (CAST(:id AS UUID), CAST(:tid AS UUID), CAST(:vid AS UUID),
                 CAST(:exam AS exam_name_enum), :subject, :name,
                 :seq, :code, CAST(:topics AS jsonb))
        """),
        {
            "id":      str(cid),
            "tid":     str(version["tenant_id"]),
            "vid":     str(version_id),
            "exam":    version["exam_name"],
            "subject": body.subject,
            "name":    body.chapter_name,
            "seq":     body.sequence_order,
            "code":    getattr(body, "chapter_code", None),
            "topics":  "[]",
        },
    )
    chapter = await _get_chapter_or_404(db, cid)
    logger.info("create_chapter id=%s version=%s", cid, version_id)
    return _row_to_chapter(chapter)


async def list_chapters(
    db:         AsyncSession,
    version_id: UUID,
    subject:    Optional[str],
    page:       int,
    page_size:  int,
    build_tree: bool = False,
) -> SyllabusChapterListResponse:
    where  = "sc.syllabus_version_id = CAST(:vid AS UUID) AND sc.is_deleted = FALSE"
    params: dict = {"vid": str(version_id)}
    if subject:
        where += " AND sc.subject = :subject"; params["subject"] = subject

    total = (await db.execute(
        text(f"SELECT COUNT(*) FROM syllabus_chapters sc WHERE {where}"), params
    )).scalar_one()

    offset = (page - 1) * page_size
    rows = (await db.execute(
        text(f"SELECT {_CHAPTER_COLS} FROM syllabus_chapters sc WHERE {where} ORDER BY sc.sequence_order LIMIT :lim OFFSET :off"),
        {**params, "lim": page_size, "off": offset},
    )).fetchall()

    items = [_row_to_chapter(dict(r._mapping)) for r in rows]
    return SyllabusChapterListResponse(
        items=items, total=int(total), page=page, page_size=page_size,
        pages=ceil(int(total) / page_size) if total else 1,
    )


async def get_chapter(db: AsyncSession, chapter_id: UUID) -> SyllabusChapterResponse:
    return _row_to_chapter(await _get_chapter_or_404(db, chapter_id))


async def update_chapter(
    db:         AsyncSession,
    chapter_id: UUID,
    body:       UpdateChapterRequest,
    current_user: CurrentUser,
) -> SyllabusChapterResponse:
    sets, params = [], {"cid": str(chapter_id)}
    if body.chapter_name is not None:
        sets.append("chapter_name = :name"); params["name"] = body.chapter_name
    if hasattr(body, "sequence_order") and body.sequence_order is not None:
        sets.append("sequence_order = :seq"); params["seq"] = body.sequence_order
    if hasattr(body, "chapter_code") and body.chapter_code is not None:
        sets.append("chapter_code = :code"); params["code"] = body.chapter_code
    if not sets:
        return _row_to_chapter(await _get_chapter_or_404(db, chapter_id))
    await db.execute(
        text(f"UPDATE syllabus_chapters SET {', '.join(sets)} WHERE id = CAST(:cid AS UUID)"),
        params,
    )
    return _row_to_chapter(await _get_chapter_or_404(db, chapter_id))


# ── Question ↔ Chapter linking ────────────────────────────────────────────────

async def link_question(
    db:         AsyncSession,
    chapter_id: UUID,
    body:       LinkQuestionRequest,
    current_user: CurrentUser,
) -> LinkQuestionResponse:
    # Verify chapter exists
    chapter = await _get_chapter_or_404(db, chapter_id)

    result = await db.execute(
        text("""
            UPDATE question_metadata
            SET syllabus_chapter_id = CAST(:cid AS UUID)
            WHERE question_id = CAST(:qid AS UUID)
            RETURNING question_id
        """),
        {"cid": str(chapter_id), "qid": str(body.question_id)},
    )
    if not result.fetchone():
        raise HTTPException(status_code=404, detail="question_metadata row not found for this question_id")

    logger.info("link_question q=%s chapter=%s", body.question_id, chapter_id)
    return LinkQuestionResponse(
        question_id=body.question_id,
        chapter_id=chapter_id,
        chapter_name=chapter["chapter_name"],
    )


async def unlink_question(
    db:          AsyncSession,
    chapter_id:  UUID,
    question_id: UUID,
    current_user: CurrentUser,
) -> dict:
    await db.execute(
        text("""
            UPDATE question_metadata
            SET syllabus_chapter_id = NULL
            WHERE question_id = CAST(:qid AS UUID)
              AND syllabus_chapter_id = CAST(:cid AS UUID)
        """),
        {"cid": str(chapter_id), "qid": str(question_id)},
    )
    return {"question_id": str(question_id), "unlinked": True}
