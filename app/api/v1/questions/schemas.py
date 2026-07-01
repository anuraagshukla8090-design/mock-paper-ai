"""
Request and response schemas for the Questions API.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, List, Optional
from uuid import UUID

from fastapi import Query
from pydantic import BaseModel, ConfigDict, Field, field_validator


class QuestionStatus(str, Enum):
    PENDING_REVIEW = "PENDING_REVIEW"
    APPROVED       = "APPROVED"
    REJECTED       = "REJECTED"


class QuestionType(str, Enum):
    SINGLE_CORRECT   = "SINGLE_CORRECT"
    MULTIPLE_CORRECT = "MULTIPLE_CORRECT"
    INTEGER          = "INTEGER"
    MATCHING         = "MATCHING"
    ASSERTION_REASON = "ASSERTION_REASON"


class Difficulty(str, Enum):
    EASY   = "EASY"
    MEDIUM = "MEDIUM"
    HARD   = "HARD"


class SourceType(str, Enum):
    PYQ                    = "PYQ"
    COACHING_MATERIAL      = "COACHING_MATERIAL"
    DPP                    = "DPP"
    TEST_SERIES            = "TEST_SERIES"
    MEMORY_BASED           = "MEMORY_BASED"
    MODULE                 = "MODULE"
    AI_GENERATED_VARIATION = "AI_GENERATED_VARIATION"


class ExamName(str, Enum):
    JEE_MAIN          = "JEE_MAIN"
    JEE_ADVANCED      = "JEE_ADVANCED"
    NEET              = "NEET"
    CUET              = "CUET"
    COACHING_SPECIFIC = "COACHING_SPECIFIC"


class QuestionSortBy(str, Enum):
    CREATED_AT = "created_at"
    CONFIDENCE = "confidence"
    EXAM_YEAR  = "exam_year"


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


class QuestionMetadataResponse(BaseModel):
    chapter:                     Optional[str]
    topic:                       Optional[str]
    difficulty:                  Optional[str]
    syllabus_chapter_id:         Optional[UUID]
    topic_confidence:            float
    chapter_confidence:          float
    difficulty_confidence:       float
    formula_confidence:          float
    diagram_confidence:          float
    diagram_link_confidence:     float
    answer_mapping_confidence:   float
    solution_mapping_confidence: float
    question_confidence:         float
    source_page_quality_score:   Optional[float]
    routing_decision:            Optional[str]

    model_config = ConfigDict(from_attributes=True)


class QuestionSourceResponse(BaseModel):
    source_type:      str
    exam_name:        str
    exam_year:        Optional[int]
    exam_paper:       Optional[str]
    source_institute: Optional[str]
    is_official_pyq:  bool
    is_memory_based:  bool
    is_superseded:    bool
    canonical_pyq_id: Optional[UUID]

    model_config = ConfigDict(from_attributes=True)


class AnswerKeyResponse(BaseModel):
    correct_options: Optional[Any]
    integer_answer:  Optional[float]
    is_verified:     bool
    verified_at:     Optional[datetime]

    model_config = ConfigDict(from_attributes=True)


class SolutionResponse(BaseModel):
    solution_text:       str
    solution_text_latex: Optional[str]
    steps:               List[Any]
    source:              str

    model_config = ConfigDict(from_attributes=True)


class DiagramResponse(BaseModel):
    id:              UUID
    storage_path:    str
    diagram_type:    str
    page_number:     Optional[int]
    bounding_box:    Optional[Any]
    link_confidence: float

    model_config = ConfigDict(from_attributes=True)


class QuestionVersionResponse(BaseModel):
    id:             UUID
    version_number: int
    question_text:  str
    status:         str
    change_reason:  Optional[str]
    changed_by:     UUID
    changed_at:     datetime

    model_config = ConfigDict(from_attributes=True)


class QuestionListItem(BaseModel):
    id:                    UUID
    question_text_preview: str
    question_type:         str
    subject:               str
    status:                str
    has_diagram:           bool
    has_formula:           bool
    is_official_pyq:       bool
    is_ai_generated:       bool
    current_version:       int
    created_at:            datetime
    chapter:               Optional[str]
    topic:                 Optional[str]
    difficulty:            Optional[str]
    question_confidence:   Optional[float]
    exam_name:             Optional[str]
    exam_year:             Optional[int]
    source_type:           Optional[str]

    model_config = ConfigDict(from_attributes=True)


class QuestionDetailResponse(BaseModel):
    id:                  UUID
    question_text:       str
    question_text_latex: Optional[str]
    options:             Optional[Any]
    question_type:       str
    subject:             str
    status:              str
    has_diagram:         bool
    has_formula:         bool
    is_official_pyq:     bool
    is_ai_generated:     bool
    language_code:       str
    current_version:     int
    page_number:         Optional[int]
    created_by:          UUID
    created_at:          datetime
    updated_at:          datetime
    metadata:            Optional[QuestionMetadataResponse]
    source:              Optional[QuestionSourceResponse]
    answer_key:          Optional[AnswerKeyResponse]
    solution:            Optional[SolutionResponse]
    diagrams:            List[DiagramResponse]

    model_config = ConfigDict(from_attributes=True)


class UpdateQuestionRequest(BaseModel):
    """
    Partial update. Fields absent from the payload are NOT updated.
    Fields present with value null ARE updated to null (use model_fields_set).
    Content fields require status = PENDING_REVIEW.
    Metadata fields are allowed at any status.
    """
    question_text:       Optional[str]  = Field(default=None, min_length=1)
    question_text_latex: Optional[str]  = None
    options:             Optional[Any]  = None
    chapter:             Optional[str]  = None
    topic:               Optional[str]  = None
    difficulty:          Optional[str]  = None
    change_reason:       Optional[str]  = Field(default=None, max_length=500)

    @field_validator("difficulty")
    @classmethod
    def difficulty_must_be_valid(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in {d.value for d in Difficulty}:
            raise ValueError(f"Invalid difficulty: {v!r}")
        return v


class RejectQuestionRequest(BaseModel):
    reason: str = Field(..., min_length=1, max_length=1000)
