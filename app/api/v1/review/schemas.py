"""
Request and response schemas for the Review Queue API.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, List, Optional
from uuid import UUID

from fastapi import Query
from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class ReviewCategory(str, Enum):
    LOW_CONF_METADATA         = "LOW_CONF_METADATA"
    LOW_CONF_FORMULA          = "LOW_CONF_FORMULA"
    LOW_CONF_ANSWER           = "LOW_CONF_ANSWER"
    LOW_CONF_DIAGRAM          = "LOW_CONF_DIAGRAM"
    DUPLICATE_CONFLICT        = "DUPLICATE_CONFLICT"
    MEMORY_BASED_UNVERIFIED   = "MEMORY_BASED_UNVERIFIED"
    AI_VARIATION_REVIEW       = "AI_VARIATION_REVIEW"


class ReviewStatus(str, Enum):
    PENDING   = "PENDING"
    ASSIGNED  = "ASSIGNED"
    RESOLVED  = "RESOLVED"
    ESCALATED = "ESCALATED"


class ReviewSortBy(str, Enum):
    DUE_AT     = "due_at"       # Most urgent first (SLA deadline)
    CREATED_AT = "created_at"   # FIFO


# ---------------------------------------------------------------------------
# Pagination
# ---------------------------------------------------------------------------

class PageParams:
    def __init__(
        self,
        page:      int = Query(default=1,  ge=1,         description="Page number (1-indexed)"),
        page_size: int = Query(default=20, ge=1, le=100, description="Items per page (max 100)"),
    ) -> None:
        self.page      = page
        self.page_size = page_size
        self.limit     = page_size
        self.offset    = (page - 1) * page_size


class PaginatedResponse[T](BaseModel):
    items:     List[T]
    total:     int
    page:      int
    page_size: int
    pages:     int

    model_config = ConfigDict(arbitrary_types_allowed=True)


# ---------------------------------------------------------------------------
# Embedded question summary (returned inside review items)
# ---------------------------------------------------------------------------

class QuestionSummary(BaseModel):
    """Lightweight question view embedded in review queue responses."""
    id:                    UUID
    question_text_preview: str          # first 250 chars
    question_type:         str
    subject:               str
    question_status:       str          # PENDING_REVIEW | APPROVED | REJECTED
    has_diagram:           bool
    has_formula:           bool
    question_confidence:   Optional[float]
    difficulty:            Optional[str]
    chapter:               Optional[str]
    exam_name:             Optional[str]
    exam_year:             Optional[int]

    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------------------
# Review queue response schemas
# ---------------------------------------------------------------------------

class ReviewQueueListItem(BaseModel):
    """Lightweight view for paginated list responses."""
    id:              UUID
    question_id:     UUID
    category:        str
    status:          str
    assigned_to:     Optional[UUID]
    assigned_at:     Optional[datetime]
    due_at:          Optional[datetime]
    sla_breached:    bool
    resolved_at:     Optional[datetime]
    escalated_to:    Optional[UUID]
    escalated_at:    Optional[datetime]
    created_at:      datetime
    updated_at:      datetime
    # Embedded question summary
    question:        QuestionSummary

    model_config = ConfigDict(from_attributes=True)


class ReviewQueueDetailResponse(ReviewQueueListItem):
    """Full detail — adds resolution, notes, escalation note."""
    ingestion_job_id: Optional[UUID]
    resolution:       Optional[str]
    escalation_note:  Optional[str]
    reviewer_notes:   Optional[str]


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------

class AssignReviewRequest(BaseModel):
    reviewer_id: UUID = Field(
        ..., description="UUID of the user to assign this review item to"
    )
    reviewer_notes: Optional[str] = Field(
        default=None, max_length=2000,
        description="Optional context notes for the reviewer",
    )


class ResolveReviewRequest(BaseModel):
    resolution: str = Field(
        ..., min_length=1, max_length=2000,
        description="Required description of how the review item was resolved",
    )
    reviewer_notes: Optional[str] = Field(
        default=None, max_length=2000,
        description="Optional final notes added during resolution",
    )


class EscalateReviewRequest(BaseModel):
    escalated_to: UUID = Field(
        ..., description="UUID of the senior reviewer to escalate to"
    )
    escalation_note: str = Field(
        ..., min_length=1, max_length=2000,
        description="Required explanation for why this item is being escalated",
    )
