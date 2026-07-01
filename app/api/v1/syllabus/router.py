"""
Syllabus API router.

Endpoints:
    POST   /api/v1/syllabus/versions                             — Create syllabus version
    GET    /api/v1/syllabus/versions                             — List versions
    GET    /api/v1/syllabus/versions/{version_id}                — Version detail
    PATCH  /api/v1/syllabus/versions/{version_id}                — Update version
    DELETE /api/v1/syllabus/versions/{version_id}                — Delete version

    POST   /api/v1/syllabus/versions/{version_id}/chapters       — Create chapter
    GET    /api/v1/syllabus/versions/{version_id}/chapters       — List chapters (flat or tree)
    GET    /api/v1/syllabus/chapters/{chapter_id}                — Chapter detail
    PATCH  /api/v1/syllabus/chapters/{chapter_id}                — Update chapter
    DELETE /api/v1/syllabus/chapters/{chapter_id}                — Delete chapter

    POST   /api/v1/syllabus/chapters/{chapter_id}/questions      — Link question to chapter
    DELETE /api/v1/syllabus/chapters/{chapter_id}/questions/{qid} — Unlink question
"""
from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.syllabus import schemas as s
from app.api.v1.syllabus import service
from app.core.dependencies import get_db, require_permission
from app.core.security import CurrentUser

router = APIRouter(prefix="/api/v1/syllabus", tags=["Syllabus"])


# ── Versions ──────────────────────────────────────────────────────────────────

@router.post(
    "/versions",
    response_model=s.SyllabusVersionResponse,
    status_code=201,
    summary="Create a syllabus version",
)
async def create_version(
    body:         s.CreateSyllabusVersionRequest,
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("syllabus:manage")),
) -> s.SyllabusVersionResponse:
    return await service.create_version(db, current_user, body)


@router.get(
    "/versions",
    response_model=s.SyllabusVersionListResponse,
    summary="List syllabus versions",
)
async def list_versions(
    page:      int           = Query(default=1,  ge=1),
    page_size: int           = Query(default=20, ge=1, le=100),
    is_current: Optional[bool] = Query(default=None, description="Filter to current/non-current versions"),
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("syllabus:read")),
) -> s.SyllabusVersionListResponse:
    return await service.list_versions(db, page, page_size, is_current)


@router.get(
    "/versions/{version_id}",
    response_model=s.SyllabusVersionResponse,
    summary="Get syllabus version detail",
)
async def get_version(
    version_id:   UUID,
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("syllabus:read")),
) -> s.SyllabusVersionResponse:
    return await service.get_version(db, version_id)


@router.patch(
    "/versions/{version_id}",
    response_model=s.SyllabusVersionResponse,
    summary="Update syllabus version",
)
async def update_version(
    version_id:   UUID,
    body:         s.UpdateSyllabusVersionRequest,
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("syllabus:manage")),
) -> s.SyllabusVersionResponse:
    return await service.update_version(db, version_id, body, current_user)


@router.delete(
    "/versions/{version_id}",
    status_code=204,
    summary="Delete syllabus version",
)
async def delete_version(
    version_id:   UUID,
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("syllabus:manage")),
) -> Response:
    # Soft-delete: mark is_deleted=TRUE
    from sqlalchemy import text
    await db.execute(
        text("UPDATE syllabus_versions SET is_deleted = TRUE WHERE id = CAST(:vid AS UUID)"),
        {"vid": str(version_id)},
    )
    return Response(status_code=204)


# ── Chapters ──────────────────────────────────────────────────────────────────

@router.post(
    "/versions/{version_id}/chapters",
    response_model=s.SyllabusChapterResponse,
    status_code=201,
    summary="Create a chapter within a syllabus version",
    description="Set `parent_chapter_id` to create a nested sub-chapter.",
)
async def create_chapter(
    version_id:   UUID,
    body:         s.CreateChapterRequest,
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("syllabus:manage")),
) -> s.SyllabusChapterResponse:
    return await service.create_chapter(db, current_user, version_id, body)


@router.get(
    "/versions/{version_id}/chapters",
    response_model=s.SyllabusChapterListResponse,
    summary="List chapters for a syllabus version",
    description=(
        "Returns chapters as a flat ordered list by default. "
        "Set `tree=true` to get a nested hierarchy (children embedded in parents)."
    ),
)
async def list_chapters(
    version_id:   UUID,
    subject:      Optional[str] = Query(default=None, description="Filter by subject"),
    page:         int           = Query(default=1, ge=1),
    page_size:    int           = Query(default=100, ge=1, le=500),
    db:           AsyncSession  = Depends(get_db),
    current_user: CurrentUser   = Depends(require_permission("syllabus:read")),
) -> s.SyllabusChapterListResponse:
    return await service.list_chapters(db, version_id, subject, page, page_size)


@router.get(
    "/chapters/{chapter_id}",
    response_model=s.SyllabusChapterResponse,
    summary="Get chapter detail",
)
async def get_chapter(
    chapter_id:   UUID,
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("syllabus:read")),
) -> s.SyllabusChapterResponse:
    return await service.get_chapter(db, chapter_id)


@router.patch(
    "/chapters/{chapter_id}",
    response_model=s.SyllabusChapterResponse,
    summary="Update a chapter",
)
async def update_chapter(
    chapter_id:   UUID,
    body:         s.UpdateChapterRequest,
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("syllabus:manage")),
) -> s.SyllabusChapterResponse:
    return await service.update_chapter(db, chapter_id, body, current_user)


@router.delete(
    "/chapters/{chapter_id}",
    status_code=204,
    summary="Delete a chapter",
)
async def delete_chapter(
    chapter_id:   UUID,
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("syllabus:manage")),
) -> Response:
    from sqlalchemy import text
    await db.execute(
        text("UPDATE syllabus_chapters SET is_deleted = TRUE WHERE id = CAST(:cid AS UUID)"),
        {"cid": str(chapter_id)},
    )
    return Response(status_code=204)


# ── Question linking ──────────────────────────────────────────────────────────

@router.post(
    "/chapters/{chapter_id}/questions",
    response_model=s.LinkQuestionResponse,
    summary="Link a question to this chapter",
    description=(
        "Sets `question_metadata.syllabus_chapter_id`. "
        "A question can only belong to one chapter at a time."
    ),
)
async def link_question(
    chapter_id:   UUID,
    body:         s.LinkQuestionRequest,
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("syllabus:manage")),
) -> s.LinkQuestionResponse:
    return await service.link_question(db, chapter_id, body, current_user)


@router.delete(
    "/chapters/{chapter_id}/questions/{question_id}",
    response_model=s.LinkQuestionResponse,
    summary="Unlink a question from this chapter",
)
async def unlink_question(
    chapter_id:   UUID,
    question_id:  UUID,
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("syllabus:manage")),
) -> s.LinkQuestionResponse:
    return await service.unlink_question(db, chapter_id, question_id, current_user)
