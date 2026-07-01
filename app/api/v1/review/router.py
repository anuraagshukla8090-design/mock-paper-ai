"""
Review Queue API router.

Endpoints:
    GET  /api/v1/review-queue                          — List items (paginated)
    GET  /api/v1/review-queue/{item_id}               — Full item detail
    POST /api/v1/review-queue/{item_id}/assign        — Assign to reviewer
    POST /api/v1/review-queue/{item_id}/resolve       — Resolve item
    POST /api/v1/review-queue/{item_id}/escalate      — Escalate to senior

RBAC:
    review:read     — list + detail
    review:assign   — assign
    review:resolve  — resolve
    review:escalate — escalate
"""
from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.review import schemas as s
from app.api.v1.review import service
from app.core.dependencies import get_db, require_permission
from app.core.security import CurrentUser

router = APIRouter(prefix="/api/v1/review-queue", tags=["Review Queue"])


@router.get(
    "",
    response_model=s.PaginatedResponse[s.ReviewQueueListItem],
    summary="List review queue items",
    description=(
        "Return a paginated list of review queue items with embedded question summaries. "
        "Default sort: due_at ASC (most urgent first). "
        "RLS ensures only the caller's tenant items are returned."
    ),
)
async def list_review_items(
    pagination:   s.PageParams      = Depends(),
    category:     Optional[str]     = Query(default=None, description="Filter by review category"),
    status:       Optional[str]     = Query(default=None, description="Filter by status"),
    assigned_to:  Optional[UUID]    = Query(default=None, description="Filter by assigned reviewer UUID"),
    sla_breached: Optional[bool]    = Query(default=None, description="Filter items with breached SLA"),
    question_id:  Optional[UUID]    = Query(default=None, description="Find items for a specific question"),
    sort_by:      s.ReviewSortBy    = Query(default=s.ReviewSortBy.DUE_AT),
    current_user: CurrentUser       = Depends(require_permission("review:read")),
    db:           AsyncSession      = Depends(get_db),
) -> s.PaginatedResponse[s.ReviewQueueListItem]:
    return await service.list_review_items(
        session=db, pagination=pagination, category=category,
        status_filter=status, assigned_to=assigned_to,
        sla_breached=sla_breached, question_id=question_id, sort_by=sort_by,
    )


@router.get(
    "/{item_id}",
    response_model=s.ReviewQueueDetailResponse,
    summary="Get review queue item detail",
)
async def get_review_item(
    item_id:      UUID,
    current_user: CurrentUser  = Depends(require_permission("review:read")),
    db:           AsyncSession = Depends(get_db),
) -> s.ReviewQueueDetailResponse:
    return await service.get_review_item(db, item_id)


@router.post(
    "/{item_id}/assign",
    response_model=s.ReviewQueueDetailResponse,
    summary="Assign review item to a reviewer",
    description=(
        "Assign or reassign a review item. Allowed from PENDING or ASSIGNED status. "
        "Returns 409 if the item is already RESOLVED or ESCALATED."
    ),
)
async def assign_review_item(
    item_id:      UUID,
    body:         s.AssignReviewRequest,
    current_user: CurrentUser  = Depends(require_permission("review:assign")),
    db:           AsyncSession = Depends(get_db),
) -> s.ReviewQueueDetailResponse:
    return await service.assign_review_item(db, item_id, body, current_user)


@router.post(
    "/{item_id}/resolve",
    response_model=s.ReviewQueueDetailResponse,
    summary="Resolve a review item",
    description=(
        "Resolve a review item with a required resolution note. Terminal state. "
        "Allowed from PENDING or ASSIGNED. Returns 409 if already RESOLVED or ESCALATED."
    ),
)
async def resolve_review_item(
    item_id:      UUID,
    body:         s.ResolveReviewRequest,
    current_user: CurrentUser  = Depends(require_permission("review:resolve")),
    db:           AsyncSession = Depends(get_db),
) -> s.ReviewQueueDetailResponse:
    return await service.resolve_review_item(db, item_id, body, current_user)


@router.post(
    "/{item_id}/escalate",
    response_model=s.ReviewQueueDetailResponse,
    summary="Escalate a review item",
    description=(
        "Escalate a review item to a senior reviewer with a required note. Terminal state. "
        "Allowed from PENDING or ASSIGNED. Returns 409 if already RESOLVED or ESCALATED."
    ),
)
async def escalate_review_item(
    item_id:      UUID,
    body:         s.EscalateReviewRequest,
    current_user: CurrentUser  = Depends(require_permission("review:escalate")),
    db:           AsyncSession = Depends(get_db),
) -> s.ReviewQueueDetailResponse:
    return await service.escalate_review_item(db, item_id, body, current_user)
