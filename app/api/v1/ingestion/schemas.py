"""
Request and response schemas for the ingestion API.

All string enums mirror the PostgreSQL enum types exactly.
Changing an enum value here requires a coordinated DB migration.
"""
from __future__ import annotations

import re
from datetime import datetime
from enum import Enum
from typing import Any, Generic, List, Optional, TypeVar
from uuid import UUID

from fastapi import Query
from pydantic import BaseModel, ConfigDict, Field, field_validator

T = TypeVar("T")


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class IngestionPaperType(str, Enum):
    TEST           = "TEST"
    DPP            = "DPP"
    MODULE         = "MODULE"
    OFFICIAL_PAPER = "OFFICIAL_PAPER"
    MEMORY_BASED   = "MEMORY_BASED"


class IngestionDocumentType(str, Enum):
    QUESTION_PAPER = "QUESTION_PAPER"
    ANSWER_KEY     = "ANSWER_KEY"
    SOLUTIONS      = "SOLUTIONS"


class IngestionJobStatus(str, Enum):
    PENDING      = "PENDING"
    RUNNING      = "RUNNING"
    COMPLETE     = "COMPLETE"
    FAILED       = "FAILED"
    REVIEW_QUEUE = "REVIEW_QUEUE"


class IngestionSetStatus(str, Enum):
    PENDING            = "PENDING"
    IN_PROGRESS        = "IN_PROGRESS"
    COMPLETE           = "COMPLETE"
    PARTIALLY_COMPLETE = "PARTIALLY_COMPLETE"
    FAILED             = "FAILED"


class IngestionStage(str, Enum):
    PRE_PROCESSING       = "PRE_PROCESSING"
    TEXT_EXTRACTION      = "TEXT_EXTRACTION"
    LAYOUT_ANALYSIS      = "LAYOUT_ANALYSIS"
    QUESTION_DETECTION   = "QUESTION_DETECTION"
    ANSWER_EXTRACTION    = "ANSWER_EXTRACTION"
    DIAGRAM_DETECTION    = "DIAGRAM_DETECTION"
    FORMULA_EXTRACTION   = "FORMULA_EXTRACTION"
    METADATA_EXTRACTION  = "METADATA_EXTRACTION"
    EMBEDDING_GENERATION = "EMBEDDING_GENERATION"
    DUPLICATE_CHECK      = "DUPLICATE_CHECK"
    CONFIDENCE_ROUTING   = "CONFIDENCE_ROUTING"
    WRITE_TO_POSTGRESQL  = "WRITE_TO_POSTGRESQL"
    WRITE_TO_QDRANT      = "WRITE_TO_QDRANT"
    COMPLETE             = "COMPLETE"


class SourceFormat(str, Enum):
    MEMORY_BASED      = "MEMORY_BASED"
    DIGITAL_LABELED   = "DIGITAL_LABELED"
    DIGITAL_UNLABELED = "DIGITAL_UNLABELED"
    SCANNED           = "SCANNED"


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


class PaginatedResponse(BaseModel, Generic[T]):
    items:     List[T]
    total:     int = Field(description="Total number of matching records")
    page:      int = Field(description="Current page number")
    page_size: int = Field(description="Items returned in this page")
    pages:     int = Field(description="Total number of pages")

    model_config = ConfigDict(arbitrary_types_allowed=True)


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------

_SAFE_PATH_RE = re.compile(r"^[a-zA-Z0-9/_\-\.]+$")


def _validate_pdf_path(path: str, field_name: str) -> str:
    path = path.strip()
    if not path:
        raise ValueError(f"{field_name} must not be empty")
    if not path.lower().endswith(".pdf"):
        raise ValueError(f"{field_name} must be a .pdf path")
    if ".." in path or "//" in path:
        raise ValueError(f"{field_name} contains illegal path sequence")
    if not _SAFE_PATH_RE.match(path):
        raise ValueError(f"{field_name} contains invalid characters")
    return path


class CreateIngestionSetRequest(BaseModel):
    set_name:            str                = Field(
        ..., min_length=1, max_length=255,
        description="Human-readable name for this ingestion set",
    )
    paper_type:          IngestionPaperType = Field(...)
    source_format:       SourceFormat       = Field(...)
    question_pdf_path:   str                = Field(...)
    answer_key_pdf_path: Optional[str]      = Field(default=None)
    solutions_pdf_path:  Optional[str]      = Field(default=None)
    notes:               Optional[str]      = Field(default=None, max_length=1000)

    @field_validator("question_pdf_path")
    @classmethod
    def validate_question_pdf(cls, v: str) -> str:
        return _validate_pdf_path(v, "question_pdf_path")

    @field_validator("answer_key_pdf_path")
    @classmethod
    def validate_answer_key_pdf(cls, v: Optional[str]) -> Optional[str]:
        return _validate_pdf_path(v, "answer_key_pdf_path") if v is not None else None

    @field_validator("solutions_pdf_path")
    @classmethod
    def validate_solutions_pdf(cls, v: Optional[str]) -> Optional[str]:
        return _validate_pdf_path(v, "solutions_pdf_path") if v is not None else None


class ResolveErrorRequest(BaseModel):
    resolution_note: str = Field(..., min_length=1, max_length=2000)


# ---------------------------------------------------------------------------
# Job response schemas
# ---------------------------------------------------------------------------

class IngestionJobResponse(BaseModel):
    id:                     UUID
    set_id:                 UUID
    document_type:          str
    status:                 str
    current_stage:          Optional[str]
    retry_count:            int
    questions_extracted:    int
    questions_ingested:     int
    page_count:             Optional[int]
    completed_stages_count: int
    error_count:            int
    celery_task_id:         Optional[str]
    started_at:             Optional[datetime]
    completed_at:           Optional[datetime]
    total_duration_ms:      Optional[int]
    created_at:             datetime
    updated_at:             datetime

    model_config = ConfigDict(from_attributes=True)


class IngestionJobDetailResponse(IngestionJobResponse):
    file_path:        str
    completed_stages: List[Any]
    stage_results:    dict


# ---------------------------------------------------------------------------
# Set response schemas
# ---------------------------------------------------------------------------

class IngestionSetResponse(BaseModel):
    id:                  UUID
    set_name:            str
    paper_type:          str
    source_format:       str
    status:              str
    source_hash:         Optional[str]
    notes:               Optional[str]
    question_pdf_path:   str
    answer_key_pdf_path: Optional[str]
    solutions_pdf_path:  Optional[str]
    total_jobs:          int
    jobs_complete:       int
    jobs_failed:         int
    jobs_running:        int
    jobs_pending:        int
    created_by:          UUID
    created_at:          datetime
    updated_at:          datetime

    model_config = ConfigDict(from_attributes=True)


class IngestionSetDetailResponse(BaseModel):
    id:                  UUID
    set_name:            str
    paper_type:          str
    source_format:       str
    status:              str
    source_hash:         Optional[str]
    notes:               Optional[str]
    question_pdf_path:   str
    answer_key_pdf_path: Optional[str]
    solutions_pdf_path:  Optional[str]
    created_by:          UUID
    created_at:          datetime
    updated_at:          datetime
    jobs:                List[IngestionJobResponse]

    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------------------
# Error response schema
# ---------------------------------------------------------------------------

class IngestionErrorResponse(BaseModel):
    id:              UUID
    job_id:          UUID
    stage:           str
    page_number:     Optional[int]
    retry_attempt:   int
    error_code:      str
    error_message:   str
    is_resolved:     bool
    resolved_by:     Optional[UUID]
    resolved_at:     Optional[datetime]
    resolution_note: Optional[str]
    created_at:      datetime

    model_config = ConfigDict(from_attributes=True)
