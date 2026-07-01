"""
Papers API router.

Endpoints:
    POST   /api/v1/papers                                — Create paper (DRAFT)
    GET    /api/v1/papers                                — List papers (paginated)
    GET    /api/v1/papers/{paper_id}                     — Paper detail with questions
    PATCH  /api/v1/papers/{paper_id}                     — Update paper metadata / status
    DELETE /api/v1/papers/{paper_id}                     — Delete a DRAFT paper
    POST   /api/v1/papers/{paper_id}/questions           — Add question to paper
    DELETE /api/v1/papers/{paper_id}/questions/{pq_id}   — Remove question from paper
    PUT    /api/v1/papers/{paper_id}/questions/reorder   — Bulk reorder questions
    GET    /api/v1/papers/{paper_id}/export              — Export approved paper as JSON
"""
from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.papers import schemas as s
from app.api.v1.papers import service
from app.core.dependencies import get_current_user, get_db, require_permission
from app.core.security import CurrentUser

router = APIRouter(prefix="/api/v1/papers", tags=["Papers"])


@router.post(
    "",
    response_model=s.PaperDetailResponse,
    status_code=201,
    summary="Create a new paper (DRAFT)",
)
async def create_paper(
    body:         s.CreatePaperRequest,
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("papers:create")),
) -> s.PaperDetailResponse:
    return await service.create_paper(db, current_user, body)


@router.get(
    "",
    response_model=s.PaperListResponse,
    summary="List papers",
)
async def list_papers(
    page:      int           = Query(default=1,  ge=1),
    page_size: int           = Query(default=20, ge=1, le=100),
    status:    Optional[str] = Query(default=None, description="DRAFT | REVIEW | APPROVED | EXPORTED | ARCHIVED"),
    exam_type: Optional[str] = Query(default=None, description="JEE_MAIN | JEE_ADVANCED | NEET | CUET | COACHING_SPECIFIC"),
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("papers:read")),
) -> s.PaperListResponse:
    return await service.list_papers(db, page, page_size, status, exam_type)


@router.get(
    "/{paper_id}",
    response_model=s.PaperDetailResponse,
    summary="Get paper detail with questions",
)
async def get_paper(
    paper_id:     UUID,
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("papers:read")),
) -> s.PaperDetailResponse:
    return await service.get_paper(db, paper_id)


@router.patch(
    "/{paper_id}",
    response_model=s.PaperDetailResponse,
    summary="Update paper metadata or status",
    description=(
        "Update any paper field. To approve a paper, set `status='APPROVED'`. "
        "Requires `papers:approve` permission for status transitions to APPROVED."
    ),
)
async def update_paper(
    paper_id:     UUID,
    body:         s.UpdatePaperRequest,
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("papers:update")),
) -> s.PaperDetailResponse:
    return await service.update_paper(db, paper_id, body, current_user)


@router.delete(
    "/{paper_id}",
    status_code=204,
    summary="Delete a paper",
)
async def delete_paper(
    paper_id:     UUID,
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("papers:update")),
) -> Response:
    await service.delete_paper(db, paper_id)
    return Response(status_code=204)


@router.post(
    "/{paper_id}/questions",
    response_model=s.PaperDetailResponse,
    summary="Add a question to the paper",
    description="Only APPROVED questions can be added. Position insertion shifts existing questions.",
)
async def add_question(
    paper_id:     UUID,
    body:         s.PaperQuestionIn,
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("papers:update")),
) -> s.PaperDetailResponse:
    return await service.add_question(db, paper_id, body)


@router.delete(
    "/{paper_id}/questions/{paper_question_id}",
    response_model=s.PaperDetailResponse,
    summary="Remove a question from the paper",
)
async def remove_question(
    paper_id:          UUID,
    paper_question_id: UUID,
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("papers:update")),
) -> s.PaperDetailResponse:
    return await service.remove_question(db, paper_id, paper_question_id)


@router.put(
    "/{paper_id}/questions/reorder",
    response_model=s.PaperDetailResponse,
    summary="Bulk reorder questions",
    description="Provide all paper questions with updated positions. Positions must be unique.",
)
async def reorder_questions(
    paper_id:     UUID,
    order:        list[dict],
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("papers:update")),
) -> s.PaperDetailResponse:
    return await service.reorder_questions(db, paper_id, order)


@router.get(
    "/{paper_id}/export",
    response_model=s.PaperExportResponse,
    summary="Export an approved paper as JSON",
    description="Paper must be in APPROVED status. Sets status to EXPORTED after export.",
)
async def export_paper(
    paper_id:     UUID,
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(require_permission("papers:export")),
) -> s.PaperExportResponse:
    return await service.export_paper(db, paper_id)
