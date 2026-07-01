"""
Papers API — request / response schemas.

Matches actual DB schema for papers table:
    id, tenant_id, title, exam_type, blueprint, seed,
    status, total_questions, total_marks, answer_key_generated,
    solutions_generated, approved_by, approved_at, current_version,
    is_deleted, created_by, created_at, updated_at

Lifecycle: DRAFT → REVIEW → APPROVED → EXPORTED/ARCHIVED
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


# ── Paper question entry ──────────────────────────────────────────────────────

class PaperQuestionIn(BaseModel):
    """A question to add to a paper, with ordering and marks."""
    question_id:    UUID
    position:       int   = Field(..., ge=1, description="Display order (1-indexed)")
    marks:          float = Field(default=4.0, gt=0)
    negative_marks: float = Field(default=1.0, ge=0)
    section_name:   Optional[str] = Field(default=None, max_length=100)


class PaperQuestionResponse(BaseModel):
    id:             UUID
    paper_id:       UUID
    question_id:    UUID
    position:       int
    marks:          float
    negative_marks: float
    section_name:   Optional[str]
    # Embedded question preview (joined from questions + question_metadata)
    question_number:   Optional[str]
    question_text:     Optional[str]
    question_type:     Optional[str]
    subject:           Optional[str]
    chapter:           Optional[str]
    difficulty:        Optional[str]

    model_config = ConfigDict(from_attributes=True)


# ── Paper CRUD ────────────────────────────────────────────────────────────────

class CreatePaperRequest(BaseModel):
    title:     str            = Field(..., min_length=1, max_length=255)
    exam_type: str            = Field(..., description="JEE_MAIN | JEE_ADVANCED | NEET | CUET | COACHING_SPECIFIC")
    blueprint: Dict[str, Any] = Field(default_factory=dict, description="Paper blueprint JSON (sections, counts, difficulty breakdown)")
    seed:      Optional[int]  = Field(default=None, description="Random seed for reproducible question selection")


class UpdatePaperRequest(BaseModel):
    title:     Optional[str]            = Field(default=None, min_length=1, max_length=255)
    blueprint: Optional[Dict[str, Any]] = Field(default=None)
    status:    Optional[str]            = Field(default=None, description="DRAFT | REVIEW | APPROVED | ARCHIVED")


class PaperResponse(BaseModel):
    id:                  UUID
    tenant_id:           UUID
    title:               str
    exam_type:           str
    blueprint:           Optional[Dict[str, Any]]
    seed:                Optional[int]
    status:              str
    total_questions:     int
    total_marks:         float
    answer_key_generated: bool
    solutions_generated: bool
    current_version:     int
    question_count:      int            # COUNT(*) from paper_questions
    created_by:          UUID
    approved_by:         Optional[UUID]
    approved_at:         Optional[datetime]
    created_at:          datetime
    updated_at:          datetime

    model_config = ConfigDict(from_attributes=True)


class PaperDetailResponse(PaperResponse):
    questions: List[PaperQuestionResponse] = []


# ── Pagination ────────────────────────────────────────────────────────────────

class PaperListResponse(BaseModel):
    items:     List[PaperResponse]
    total:     int
    page:      int
    page_size: int
    pages:     int


# ── Export ────────────────────────────────────────────────────────────────────

class PaperExportResponse(BaseModel):
    paper_id:    UUID
    title:       str
    exported_at: datetime
    format:      str        # "json"
    data:        Any        # full paper payload
