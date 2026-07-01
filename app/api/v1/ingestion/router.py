"""
Ingestion API router.

Endpoints:
    POST   /api/v1/ingestion/upload                 — Upload a PDF (returns path for set creation)
    POST   /api/v1/ingestion/sets                   — Create ingestion set + jobs
    GET    /api/v1/ingestion/sets                   — List sets (paginated)
    GET    /api/v1/ingestion/sets/{set_id}          — Set detail with jobs
    GET    /api/v1/ingestion/jobs                   — List jobs (paginated, filterable)
    GET    /api/v1/ingestion/jobs/{job_id}          — Job detail with stage progress
    GET    /api/v1/ingestion/jobs/{job_id}/errors   — Job errors (paginated)
    POST   /api/v1/ingestion/jobs/{job_id}/retry    — Retry a FAILED job
    PATCH  /api/v1/ingestion/errors/{error_id}/resolve — Resolve an error record
"""
from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, File, Query, UploadFile, status as http_status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.ingestion import schemas as s
from app.api.v1.ingestion import service
from app.core.dependencies import get_db, require_permission
from app.core.security import CurrentUser

router = APIRouter(prefix="/api/v1/ingestion", tags=["Ingestion"])


@router.post(
    "/upload",
    summary="Upload a PDF file",
    description=(
        "Upload a PDF and receive the path/URL to pass into `question_pdf_path`, "
        "`answer_key_pdf_path`, or `solutions_pdf_path` when creating an ingestion set. "
        "Storage backend (local disk or Cloudflare R2) is set via STORAGE_BACKEND env var."
    ),
)
async def upload_pdf(
    file:         UploadFile  = File(..., description="PDF file — must be .pdf"),
    current_user: CurrentUser = Depends(require_permission("ingestion:trigger")),
) -> dict:
    return await service.upload_pdf(file, current_user)


@router.post(
    "/sets",
    response_model=s.IngestionSetDetailResponse,
    status_code=http_status.HTTP_201_CREATED,
    summary="Create ingestion set",
)
async def create_ingestion_set(
    body:         s.CreateIngestionSetRequest,
    current_user: CurrentUser  = Depends(require_permission("ingestion:trigger")),
    db:           AsyncSession = Depends(get_db),
) -> s.IngestionSetDetailResponse:
    return await service.create_ingestion_set(db, current_user, body)


@router.get(
    "/sets",
    response_model=s.PaginatedResponse[s.IngestionSetResponse],
    summary="List ingestion sets",
)
async def list_ingestion_sets(
    pagination:    s.PageParams  = Depends(),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    current_user:  CurrentUser   = Depends(require_permission("ingestion:read")),
    db:            AsyncSession  = Depends(get_db),
) -> s.PaginatedResponse[s.IngestionSetResponse]:
    return await service.list_ingestion_sets(db, pagination, status_filter)


@router.get(
    "/sets/{set_id}",
    response_model=s.IngestionSetDetailResponse,
    summary="Get ingestion set detail",
)
async def get_ingestion_set(
    set_id:       UUID,
    current_user: CurrentUser  = Depends(require_permission("ingestion:read")),
    db:           AsyncSession = Depends(get_db),
) -> s.IngestionSetDetailResponse:
    return await service.get_ingestion_set(db, set_id)


@router.get(
    "/jobs",
    response_model=s.PaginatedResponse[s.IngestionJobResponse],
    summary="List ingestion jobs",
)
async def list_ingestion_jobs(
    pagination: s.PageParams   = Depends(),
    set_id:     Optional[UUID] = Query(default=None),
    status:     Optional[str]  = Query(default=None),
    doc_type:   Optional[str]  = Query(default=None, alias="document_type"),
    current_user: CurrentUser  = Depends(require_permission("ingestion:read")),
    db:           AsyncSession = Depends(get_db),
) -> s.PaginatedResponse[s.IngestionJobResponse]:
    return await service.list_ingestion_jobs(db, pagination, set_id, status, doc_type)


@router.get(
    "/jobs/{job_id}",
    response_model=s.IngestionJobDetailResponse,
    summary="Get ingestion job detail",
)
async def get_ingestion_job(
    job_id:       UUID,
    current_user: CurrentUser  = Depends(require_permission("ingestion:read")),
    db:           AsyncSession = Depends(get_db),
) -> s.IngestionJobDetailResponse:
    return await service.get_ingestion_job(db, job_id)


@router.get(
    "/jobs/{job_id}/errors",
    response_model=s.PaginatedResponse[s.IngestionErrorResponse],
    summary="List job errors",
)
async def list_job_errors(
    job_id:      UUID,
    pagination:  s.PageParams   = Depends(),
    is_resolved: Optional[bool] = Query(default=None),
    stage:       Optional[str]  = Query(default=None),
    current_user: CurrentUser   = Depends(require_permission("ingestion:read")),
    db:           AsyncSession  = Depends(get_db),
) -> s.PaginatedResponse[s.IngestionErrorResponse]:
    return await service.list_job_errors(db, job_id, pagination, is_resolved, stage)


@router.post(
    "/jobs/{job_id}/retry",
    response_model=s.IngestionJobResponse,
    summary="Retry a failed job",
    description=(
        "Reset a FAILED job to PENDING. completed_stages is preserved — "
        "the pipeline resumes from the failed stage. Increments retry_count."
    ),
)
async def retry_ingestion_job(
    job_id:       UUID,
    current_user: CurrentUser  = Depends(require_permission("ingestion:retry")),
    db:           AsyncSession = Depends(get_db),
) -> s.IngestionJobResponse:
    return await service.retry_ingestion_job(db, job_id, current_user)


@router.post(
    "/sets/{set_id}/trigger",
    response_model=s.IngestionSetDetailResponse,
    summary="Trigger all pending jobs in an ingestion set",
    description=(
        "Dispatches all PENDING jobs in the set to the Celery ingestion queue. "
        "Idempotent — jobs already RUNNING or COMPLETE are not re-queued."
    ),
)
async def trigger_ingestion_set(
    set_id:       UUID,
    current_user: CurrentUser  = Depends(require_permission("ingestion:trigger")),
    db:           AsyncSession = Depends(get_db),
) -> s.IngestionSetDetailResponse:
    return await service.trigger_ingestion_set(db, set_id)


@router.patch(
    "/errors/{error_id}/resolve",
    response_model=s.IngestionErrorResponse,
    summary="Resolve an ingestion error",
)
async def resolve_ingestion_error(
    error_id:     UUID,
    body:         s.ResolveErrorRequest,
    current_user: CurrentUser  = Depends(require_permission("ingestion:retry")),
    db:           AsyncSession = Depends(get_db),
) -> s.IngestionErrorResponse:
    return await service.resolve_ingestion_error(db, error_id, body, current_user)
