"""
Search API router.

Endpoints:
    POST /api/v1/search/semantic          — Qdrant ANN + PostgreSQL hydration
    POST /api/v1/search/filter            — SQL filter with pagination
    GET  /api/v1/search/similar/{id}      — ANN from stored/re-embedded vector

All endpoints require the `questions:search` permission.
"""
from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.search import service
from app.api.v1.search.schemas import (
    FilterSearchRequest,
    FilterSearchResponse,
    SemanticSearchRequest,
    SemanticSearchResponse,
    SimilarSearchResponse,
)
from app.core.dependencies import get_current_user, get_db, require_permission
from app.core.security import CurrentUser

router = APIRouter(prefix="/api/v1/search", tags=["Search"])

_search_permission = require_permission("questions:search")


@router.post(
    "/semantic",
    response_model=SemanticSearchResponse,
    summary="Semantic search via Qdrant",
    description=(
        "Embeds `query` with text-embedding-3-small, runs ANN search in Qdrant "
        "scoped to the caller's tenant, and returns the matching questions hydrated "
        "from PostgreSQL ordered by cosine similarity (descending). "
        "Optional payload filters (subject, chapter, difficulty, exam_name) are "
        "applied inside Qdrant before scoring."
    ),
)
async def semantic_search(
    body:         SemanticSearchRequest,
    db:           AsyncSession     = Depends(get_db),
    current_user: CurrentUser      = Depends(get_current_user),
    _:            None             = Depends(_search_permission),
) -> SemanticSearchResponse:
    return await service.semantic_search(db, current_user, body)


@router.post(
    "/filter",
    response_model=FilterSearchResponse,
    summary="Filter-based question search",
    description=(
        "Searches questions using SQL filters on subject, chapter (ILIKE), topic "
        "(ILIKE), difficulty, question_type, exam_name, has_formula, has_diagram, "
        "and status. Returns paginated results ordered by created_at DESC. "
        "No vector lookup — fast, deterministic, and useful for browsing."
    ),
)
async def filter_search(
    body:         FilterSearchRequest,
    db:           AsyncSession     = Depends(get_db),
    current_user: CurrentUser      = Depends(get_current_user),
    _:            None             = Depends(_search_permission),
) -> FilterSearchResponse:
    return await service.filter_search(db, current_user, body)


@router.get(
    "/similar/{question_id}",
    response_model=SimilarSearchResponse,
    summary="Find questions similar to a given question",
    description=(
        "Retrieves the question's stored vector from Qdrant (falls back to "
        "re-embedding the question text if not indexed yet), then runs ANN to find "
        "the most similar questions for the same tenant. The source question is "
        "excluded from results. Useful for deduplication review and 'more like this' "
        "features in the paper builder."
    ),
)
async def similar_questions(
    question_id:  UUID,
    limit:        int          = Query(default=5, ge=1, le=20, description="Number of similar questions to return"),
    db:           AsyncSession = Depends(get_db),
    current_user: CurrentUser  = Depends(get_current_user),
    _:            None         = Depends(_search_permission),
) -> SimilarSearchResponse:
    return await service.similar_questions(db, current_user, question_id, limit)
