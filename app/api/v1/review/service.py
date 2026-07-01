"""
Review Queue service layer.

All database access uses raw SQL via SQLAlchemy text().
RLS is active on every session. This module never calls commit/rollback.

State machine:
    PENDING   -> ASSIGNED  (assign)
    PENDING   -> RESOLVED  (resolve without assigning first)
    PENDING   -> ESCALATED (escalate without assigning first)
    ASSIGNED  -> RESOLVED  (resolve after assignment)
    ASSIGNED  -> ESCALATED (escalate after assignment)
    RESOLVED  -> terminal  (no further transitions)
    ESCALATED -> terminal  (no further transitions)

Assign allows reassignment (ASSIGNED -> ASSIGNED) so admins can
redistribute load without going through a resolve cycle.
"""
from __future__ import annotations

import logging
from typing import Optional
from uuid import UUID

from fastapi import HTTPException, status as http_status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.review.schemas import (
    AssignReviewRequest,
    EscalateReviewRequest,
    PageParams,
    PaginatedResponse,
    QuestionSummary,
    ResolveReviewRequest,
    ReviewQueueDetailResponse,
    ReviewQueueListItem,
    ReviewSortBy,
)
from app.core.security import CurrentUser

logger = logging.getLogger(__name__)

# Allowed source statuses for each transition.
_ASSIGN_FROM     = ("PENDING", "ASSIGNED")   # reassignment allowed
_RESOLVE_FROM    = ("PENDING", "ASSIGNED")
_ESCALATE_FROM   = ("PENDING", "ASSIGNED")
_TERMINAL_STATUS = ("RESOLVED", "ESCALATED")


# ---------------------------------------------------------------------------
# Helpers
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


_SORT_MAP: dict[str, str] = {
    ReviewSortBy.DUE_AT:     "rq.due_at ASC NULLS LAST",
    ReviewSortBy.CREATED_AT: "rq.created_at ASC",
}

_QUESTION_SUMMARY_COLS = """
    q.id                                  AS question_id_col,
    LEFT(q.question_text, 250)            AS question_text_preview,
    q.question_type,
    q.subject,
    q.status                              AS question_status,
    q.has_diagram,
    q.has_formula,
    qm.question_confidence,
    qm.difficulty,
    qm.chapter,
    qs.exam_name,
    qs.exam_year
"""


def _build_question_summary(data: dict) -> QuestionSummary:
    return QuestionSummary(
        id                    = data["question_id"],
        question_text_preview = data["question_text_preview"],
        question_type         = data["question_type"],
        subject               = data["subject"],
        question_status       = data["question_status"],
        has_diagram           = data["has_diagram"],
        has_formula           = data["has_formula"],
        question_confidence   = data.get("question_confidence"),
        difficulty            = data.get("difficulty"),
        chapter               = data.get("chapter"),
        exam_name             = data.get("exam_name"),
        exam_year             = data.get("exam_year"),
    )


def _build_list_item(data: dict) -> ReviewQueueListItem:
    return ReviewQueueListItem(
        id           = data["id"],
        question_id  = data["question_id"],
        category     = data["category"],
        status       = data["status"],
        assigned_to  = data.get("assigned_to"),
        assigned_at  = data.get("assigned_at"),
        due_at       = data.get("due_at"),
        sla_breached = data["sla_breached"],
        resolved_at  = data.get("resolved_at"),
        escalated_to = data.get("escalated_to"),
        escalated_at = data.get("escalated_at"),
        created_at   = data["created_at"],
        updated_at   = data["updated_at"],
        question     = _build_question_summary(data),
    )


def _build_detail(data: dict) -> ReviewQueueDetailResponse:
    return ReviewQueueDetailResponse(
        id               = data["id"],
        question_id      = data["question_id"],
        ingestion_job_id = data.get("ingestion_job_id"),
        category         = data["category"],
        status           = data["status"],
        assigned_to      = data.get("assigned_to"),
        assigned_at      = data.get("assigned_at"),
        due_at           = data.get("due_at"),
        sla_breached     = data["sla_breached"],
        resolved_at      = data.get("resolved_at"),
        resolution       = data.get("resolution"),
        escalated_to     = data.get("escalated_to"),
        escalated_at     = data.get("escalated_at"),
        escalation_note  = data.get("escalation_note"),
        reviewer_notes   = data.get("reviewer_notes"),
        created_at       = data["created_at"],
        updated_at       = data["updated_at"],
        question         = _build_question_summary(data),
    )


async def _fetch_item(
    session: AsyncSession,
    item_id: UUID,
) -> dict:
    """Fetch one review queue item with embedded question summary. Raises 404 if missing."""
    result = await session.execute(
        text(f"""
            SELECT
                rq.id, rq.question_id, rq.ingestion_job_id,
                rq.category, rq.status, rq.assigned_to, rq.assigned_at,
                rq.due_at, rq.sla_breached, rq.resolved_at, rq.resolution,
                rq.escalated_to, rq.escalated_at, rq.escalation_note,
                rq.reviewer_notes, rq.created_at, rq.updated_at,
                {_QUESTION_SUMMARY_COLS}
            FROM review_queue rq
            JOIN      questions       q  ON q.id  = rq.question_id
            LEFT JOIN question_metadata qm ON qm.question_id = rq.question_id
            LEFT JOIN question_sources  qs ON qs.question_id = rq.question_id
            WHERE rq.id = :item_id
        """),
        {"item_id": str(item_id)},
    )
    row = result.fetchone()
    if row is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Review queue item {item_id} not found",
        )
    return _row(row)


# ---------------------------------------------------------------------------
# list_review_items
# ---------------------------------------------------------------------------

async def list_review_items(
    session:      AsyncSession,
    pagination:   PageParams,
    category:     Optional[str]      = None,
    status_filter: Optional[str]     = None,
    assigned_to:  Optional[UUID]     = None,
    sla_breached: Optional[bool]     = None,
    question_id:  Optional[UUID]     = None,
    sort_by:      ReviewSortBy       = ReviewSortBy.DUE_AT,
) -> PaginatedResponse[ReviewQueueListItem]:
    """
    Paginated list of review queue items with embedded question summaries.

    Default sort: due_at ASC NULLS LAST (most urgent first).
    RLS ensures only the caller's tenant items are returned.
    """
    conditions: list[str] = []
    params: dict = {"limit": pagination.limit, "offset": pagination.offset}

    if category:
        conditions.append("rq.category = CAST(:category AS review_category_enum)")
        params["category"] = category

    if status_filter:
        conditions.append("rq.status = CAST(:status AS review_status_enum)")
        params["status"] = status_filter

    if assigned_to is not None:
        conditions.append("rq.assigned_to = :assigned_to")
        params["assigned_to"] = str(assigned_to)

    if sla_breached is not None:
        conditions.append("rq.sla_breached = :sla_breached")
        params["sla_breached"] = sla_breached

    if question_id is not None:
        conditions.append("rq.question_id = :question_id")
        params["question_id"] = str(question_id)

    where        = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    order_clause = _SORT_MAP.get(sort_by, "rq.due_at ASC NULLS LAST")

    result = await session.execute(
        text(f"""
            SELECT
                rq.id, rq.question_id, rq.category, rq.status,
                rq.assigned_to, rq.assigned_at, rq.due_at, rq.sla_breached,
                rq.resolved_at, rq.escalated_to, rq.escalated_at,
                rq.created_at, rq.updated_at,
                {_QUESTION_SUMMARY_COLS},
                COUNT(*) OVER () AS total_count
            FROM review_queue rq
            JOIN      questions        q  ON q.id  = rq.question_id
            LEFT JOIN question_metadata qm ON qm.question_id = rq.question_id
            LEFT JOIN question_sources  qs ON qs.question_id = rq.question_id
            {where}
            ORDER BY {order_clause}
            LIMIT :limit OFFSET :offset
        """),
        params,
    )

    rows  = result.fetchall()
    items = [_build_list_item(_row(r)) for r in rows]
    return PaginatedResponse[ReviewQueueListItem](items=items, **_paginate(rows, pagination))


# ---------------------------------------------------------------------------
# get_review_item
# ---------------------------------------------------------------------------

async def get_review_item(
    session: AsyncSession,
    item_id: UUID,
) -> ReviewQueueDetailResponse:
    """Full detail for one review queue item."""
    data = await _fetch_item(session, item_id)
    return _build_detail(data)


# ---------------------------------------------------------------------------
# assign_review_item
# ---------------------------------------------------------------------------

async def assign_review_item(
    session:      AsyncSession,
    item_id:      UUID,
    request:      AssignReviewRequest,
    current_user: CurrentUser,
) -> ReviewQueueDetailResponse:
    """
    Assign (or reassign) a review item to a reviewer.

    Allowed from: PENDING, ASSIGNED (reassignment).
    Raises 409 if item is already RESOLVED or ESCALATED.
    Raises 404 if item not found.
    """
    placeholders = ", ".join(f"'{s}'" for s in _ASSIGN_FROM)

    result = await session.execute(
        text(f"""
            UPDATE review_queue
            SET
                status         = 'ASSIGNED',
                assigned_to    = :assigned_to,
                assigned_at    = NOW(),
                reviewer_notes = COALESCE(:reviewer_notes, reviewer_notes),
                updated_at     = NOW()
            WHERE id = :item_id
              AND CAST(status AS TEXT) IN ({placeholders})
            RETURNING id
        """),
        {
            "item_id":        str(item_id),
            "assigned_to":    str(request.reviewer_id),
            "reviewer_notes": request.reviewer_notes,
        },
    )
    if result.fetchone() is None:
        await _raise_transition_error(session, item_id, "assigned", _ASSIGN_FROM)

    logger.info(
        "Review item %s assigned to %s by %s",
        item_id, request.reviewer_id, current_user.user_id,
    )
    data = await _fetch_item(session, item_id)
    return _build_detail(data)


# ---------------------------------------------------------------------------
# resolve_review_item
# ---------------------------------------------------------------------------

async def resolve_review_item(
    session:      AsyncSession,
    item_id:      UUID,
    request:      ResolveReviewRequest,
    current_user: CurrentUser,
) -> ReviewQueueDetailResponse:
    """
    Resolve a review item. Terminal state — cannot be undone via API.

    Allowed from: PENDING, ASSIGNED.
    """
    placeholders = ", ".join(f"'{s}'" for s in _RESOLVE_FROM)

    result = await session.execute(
        text(f"""
            UPDATE review_queue
            SET
                status         = 'RESOLVED',
                resolved_at    = NOW(),
                resolution     = :resolution,
                reviewer_notes = COALESCE(:reviewer_notes, reviewer_notes),
                updated_at     = NOW()
            WHERE id = :item_id
              AND CAST(status AS TEXT) IN ({placeholders})
            RETURNING id
        """),
        {
            "item_id":        str(item_id),
            "resolution":     request.resolution,
            "reviewer_notes": request.reviewer_notes,
        },
    )
    if result.fetchone() is None:
        await _raise_transition_error(session, item_id, "resolved", _RESOLVE_FROM)

    logger.info("Review item %s resolved by %s", item_id, current_user.user_id)
    data = await _fetch_item(session, item_id)
    return _build_detail(data)


# ---------------------------------------------------------------------------
# escalate_review_item
# ---------------------------------------------------------------------------

async def escalate_review_item(
    session:      AsyncSession,
    item_id:      UUID,
    request:      EscalateReviewRequest,
    current_user: CurrentUser,
) -> ReviewQueueDetailResponse:
    """
    Escalate a review item to a senior reviewer. Terminal state.

    Allowed from: PENDING, ASSIGNED.
    """
    placeholders = ", ".join(f"'{s}'" for s in _ESCALATE_FROM)

    result = await session.execute(
        text(f"""
            UPDATE review_queue
            SET
                status          = 'ESCALATED',
                escalated_to    = :escalated_to,
                escalated_at    = NOW(),
                escalation_note = :escalation_note,
                updated_at      = NOW()
            WHERE id = :item_id
              AND CAST(status AS TEXT) IN ({placeholders})
            RETURNING id
        """),
        {
            "item_id":         str(item_id),
            "escalated_to":    str(request.escalated_to),
            "escalation_note": request.escalation_note,
        },
    )
    if result.fetchone() is None:
        await _raise_transition_error(session, item_id, "escalated", _ESCALATE_FROM)

    logger.info(
        "Review item %s escalated to %s by %s",
        item_id, request.escalated_to, current_user.user_id,
    )
    data = await _fetch_item(session, item_id)
    return _build_detail(data)


# ---------------------------------------------------------------------------
# Shared error helper
# ---------------------------------------------------------------------------

async def _raise_transition_error(
    session:      AsyncSession,
    item_id:      UUID,
    target_state: str,
    allowed_from: tuple[str, ...],
) -> None:
    """
    Distinguish 404 (item not found) from 409 (wrong state for transition).
    Always raises — never returns.
    """
    check = await session.execute(
        text("SELECT status FROM review_queue WHERE id = :id"),
        {"id": str(item_id)},
    )
    existing = check.fetchone()
    if existing is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Review queue item {item_id} not found",
        )
    raise HTTPException(
        status_code=http_status.HTTP_409_CONFLICT,
        detail=(
            f"Item cannot be {target_state} — current status is '{existing.status}'. "
            f"Allowed from: {', '.join(allowed_from)}."
        ),
    )
