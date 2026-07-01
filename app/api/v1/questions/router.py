"""
Questions API router.

Endpoints:
    GET   /api/v1/questions                    — Search and list questions
    GET   /api/v1/questions/{id}               — Full question detail
    PATCH /api/v1/questions/{id}               — Update content and/or metadata
    POST  /api/v1/questions/{id}/approve       — Approve a PENDING_REVIEW question
    POST  /api/v1/questions/{id}/reject        — Reject a PENDING_REVIEW question
    GET   /api/v1/questions/{id}/versions      — Version history
"""
from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.questions import schemas as s
from app.api.v1.questions import service
from app.core.dependencies import get_db, require_permission
from app.core.security import CurrentUser

router = APIRouter(prefix="/api/v1/questions", tags=["Questions"])


@router.get(
    "",
    response_model=s.PaginatedResponse[s.QuestionListItem],
    summary="List and search questions",
)
async def list_questions(
    pagination:      s.PageParams     = Depends(),
    search:          Optional[str]    = Query(default=None, max_length=500),
    status:          Optional[str]    = Query(default=None),
    subject:         Optional[str]    = Query(default=None),
    question_type:   Optional[str]    = Query(default=None),
    difficulty:      Optional[str]    = Query(default=None),
    exam_name:       Optional[str]    = Query(default=None),
    exam_year:       Optional[int]    = Query(default=None),
    is_official_pyq: Optional[bool]   = Query(default=None),
    is_ai_generated: Optional[bool]   = Query(default=None),
    chapter_id:      Optional[UUID]   = Query(default=None),
    sort_by:         s.QuestionSortBy = Query(default=s.QuestionSortBy.CREATED_AT),
    current_user:    CurrentUser      = Depends(require_permission("questions:read")),
    db:              AsyncSession     = Depends(get_db),
) -> s.PaginatedResponse[s.QuestionListItem]:
    return await service.list_questions(
        session=db, pagination=pagination, search=search,
        status_filter=status, subject=subject, question_type=question_type,
        difficulty=difficulty, exam_name=exam_name, exam_year=exam_year,
        is_official_pyq=is_official_pyq, is_ai_generated=is_ai_generated,
        chapter_id=chapter_id, sort_by=sort_by,
    )


@router.get(
    "/{question_id}",
    response_model=s.QuestionDetailResponse,
    summary="Get question detail",
)
async def get_question(
    question_id:  UUID,
    current_user: CurrentUser  = Depends(require_permission("questions:read")),
    db:           AsyncSession = Depends(get_db),
) -> s.QuestionDetailResponse:
    return await service.get_question(db, question_id)


@router.patch(
    "/{question_id}",
    response_model=s.QuestionDetailResponse,
    summary="Update question content and/or metadata",
)
async def update_question(
    question_id:  UUID,
    body:         s.UpdateQuestionRequest,
    current_user: CurrentUser  = Depends(require_permission("questions:update")),
    db:           AsyncSession = Depends(get_db),
) -> s.QuestionDetailResponse:
    return await service.update_question(db, current_user, question_id, body)


@router.post(
    "/{question_id}/approve",
    response_model=s.QuestionDetailResponse,
    summary="Approve a question",
)
async def approve_question(
    question_id:  UUID,
    current_user: CurrentUser  = Depends(require_permission("questions:approve")),
    db:           AsyncSession = Depends(get_db),
) -> s.QuestionDetailResponse:
    return await service.approve_question(db, current_user, question_id)


@router.post(
    "/{question_id}/reject",
    response_model=s.QuestionDetailResponse,
    summary="Reject a question",
)
async def reject_question(
    question_id:  UUID,
    body:         s.RejectQuestionRequest,
    current_user: CurrentUser  = Depends(require_permission("questions:reject")),
    db:           AsyncSession = Depends(get_db),
) -> s.QuestionDetailResponse:
    return await service.reject_question(db, current_user, question_id, body)


@router.get(
    "/{question_id}/versions",
    response_model=s.PaginatedResponse[s.QuestionVersionResponse],
    summary="List question version history",
)
async def list_question_versions(
    question_id:  UUID,
    pagination:   s.PageParams = Depends(),
    current_user: CurrentUser  = Depends(require_permission("questions:read")),
    db:           AsyncSession = Depends(get_db),
) -> s.PaginatedResponse[s.QuestionVersionResponse]:
    return await service.list_question_versions(db, question_id, pagination)
