"""
Search API — request / response schemas.
"""
from __future__ import annotations

from typing import Any, Optional
from uuid import UUID

from pydantic import BaseModel, Field


# ── Shared result shape ───────────────────────────────────────────────────────

class QuestionResult(BaseModel):
    """A single question returned by any search endpoint."""
    id:                  UUID
    question_number:     Optional[str]
    question_text:       str
    question_text_latex: Optional[str]
    options:             Optional[dict[str, Any]]
    question_type:       str
    subject:             str
    has_formula:         bool
    has_diagram:         bool
    status:              str
    # Metadata (from question_metadata join)
    chapter:             Optional[str]
    topic:               Optional[str]
    difficulty:          Optional[str]
    # Source (from question_sources join)
    exam_name:           Optional[str]
    is_memory_based:     Optional[bool]
    # Similarity score — only populated by semantic / similar endpoints
    similarity_score:    Optional[float] = None


# ── Semantic search ───────────────────────────────────────────────────────────

class SemanticSearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000, description="Natural-language search query")
    # Optional pre-filters applied inside Qdrant before ANN
    subject:    Optional[str] = Field(default=None, description="Filter by subject (exact match)")
    chapter:    Optional[str] = Field(default=None, description="Filter by chapter (exact match)")
    difficulty: Optional[str] = Field(default=None, description="EASY | MEDIUM | HARD")
    exam_name:  Optional[str] = Field(default=None, description="JEE_MAIN | JEE_ADVANCED | NEET | CUET | COACHING_SPECIFIC")
    limit:      int   = Field(default=10, ge=1, le=50,   description="Maximum results to return")
    min_score:  float = Field(default=0.70, ge=0.0, le=1.0, description="Minimum cosine similarity threshold")


class SemanticSearchResponse(BaseModel):
    query:   str
    total:   int
    results: list[QuestionResult]


# ── Filter search ─────────────────────────────────────────────────────────────

class FilterSearchRequest(BaseModel):
    subject:       Optional[str]  = None
    chapter:       Optional[str]  = Field(default=None, description="Partial match (ILIKE)")
    topic:         Optional[str]  = Field(default=None, description="Partial match (ILIKE)")
    difficulty:    Optional[str]  = None   # EASY | MEDIUM | HARD
    question_type: Optional[str]  = None   # SINGLE_CORRECT | INTEGER | etc.
    exam_name:     Optional[str]  = None
    has_formula:   Optional[bool] = None
    has_diagram:   Optional[bool] = None
    status:        str            = Field(default="APPROVED")
    page:          int            = Field(default=1, ge=1)
    page_size:     int            = Field(default=20, ge=1, le=100)


class FilterSearchResponse(BaseModel):
    total:       int
    page:        int
    page_size:   int
    total_pages: int
    results:     list[QuestionResult]


# ── Similar questions ─────────────────────────────────────────────────────────

class SimilarSearchResponse(BaseModel):
    question_id: UUID
    total:       int
    results:     list[QuestionResult]
