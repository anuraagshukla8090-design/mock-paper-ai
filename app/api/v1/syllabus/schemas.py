"""
Syllabus API — request / response schemas.

Matches actual DB schema (syllabus_versions + syllabus_chapters).
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, List, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


# ── Syllabus Version ──────────────────────────────────────────────────────────

class CreateSyllabusVersionRequest(BaseModel):
    version_name:   str           = Field(..., min_length=1, max_length=255, description="e.g. 'JEE Main 2025'")
    exam_name:      str           = Field(..., description="JEE_MAIN | JEE_ADVANCED | NEET | CUET | COACHING_SPECIFIC")
    subject:        str           = Field(..., description="Physics | Chemistry | Mathematics | Biology | Other")
    effective_from: Optional[date] = Field(default=None, description="Date this version takes effect")
    effective_to:   Optional[date] = Field(default=None, description="Date this version expires (null = indefinite)")
    is_current:     bool           = Field(default=False)
    change_notes:   Optional[str]  = Field(default=None, max_length=2000)


class UpdateSyllabusVersionRequest(BaseModel):
    version_name:  Optional[str]  = Field(default=None, min_length=1, max_length=255)
    change_notes:  Optional[str]  = Field(default=None, max_length=2000)
    is_current:    Optional[bool] = Field(default=None)
    effective_to:  Optional[date] = Field(default=None)


class SyllabusVersionResponse(BaseModel):
    id:             UUID
    tenant_id:      UUID
    exam_name:      str
    subject:        str
    version_name:   str
    effective_from: Optional[date]
    effective_to:   Optional[date]
    is_current:     bool
    change_notes:   Optional[str]
    chapter_count:  int
    created_by:     Optional[UUID]
    created_at:     datetime
    updated_at:     Optional[datetime]

    model_config = ConfigDict(from_attributes=True)


# ── Syllabus Chapter ──────────────────────────────────────────────────────────

class CreateChapterRequest(BaseModel):
    chapter_name:   str            = Field(..., min_length=1, max_length=255)
    subject:        str            = Field(..., description="Physics | Chemistry | Mathematics | Biology | Other")
    sequence_order: int            = Field(default=1, ge=1)
    chapter_code:   Optional[str]  = Field(default=None, max_length=50, description="e.g. PHY-KIN for Kinematics")


class UpdateChapterRequest(BaseModel):
    chapter_name:   Optional[str] = Field(default=None, min_length=1, max_length=255)
    sequence_order: Optional[int] = Field(default=None, ge=1)
    chapter_code:   Optional[str] = Field(default=None)


class SyllabusChapterResponse(BaseModel):
    id:                  UUID
    syllabus_version_id: UUID
    tenant_id:           UUID
    exam_name:           str
    subject:             str
    chapter_name:        str
    sequence_order:      int
    chapter_code:        Optional[str]
    topics:              Optional[Any]   # jsonb list of subtopics
    question_count:      int
    created_at:          datetime
    updated_at:          Optional[datetime]

    model_config = ConfigDict(from_attributes=True)


# ── Link question to chapter ──────────────────────────────────────────────────

class LinkQuestionRequest(BaseModel):
    question_id: UUID


class LinkQuestionResponse(BaseModel):
    chapter_id:   UUID
    question_id:  UUID
    chapter_name: str


# ── Page params ───────────────────────────────────────────────────────────────

class PageParams(BaseModel):
    page:      int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)


# ── List responses ────────────────────────────────────────────────────────────

class SyllabusVersionListResponse(BaseModel):
    items:     List[SyllabusVersionResponse]
    total:     int
    page:      int
    page_size: int
    pages:     int


class SyllabusChapterListResponse(BaseModel):
    items:     List[SyllabusChapterResponse]
    total:     int
    page:      int
    page_size: int
    pages:     int
