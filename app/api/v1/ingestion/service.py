"""
Ingestion service layer.

All database access uses raw SQL via SQLAlchemy text().
No ORM. No SQLAlchemy models. PostgreSQL is the source of truth.

RLS is active on every session yielded by get_db().
Queries do not need explicit tenant_id filters — RLS applies them.

Transaction ownership:
    The get_db() dependency owns the transaction lifecycle.
    This module never calls session.commit() or session.rollback().
"""
from __future__ import annotations

import logging
from typing import Optional
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.ingestion.schemas import (
    CreateIngestionSetRequest,
    IngestionErrorResponse,
    IngestionJobDetailResponse,
    IngestionJobResponse,
    IngestionSetDetailResponse,
    IngestionSetResponse,
    PageParams,
    PaginatedResponse,
    ResolveErrorRequest,
)
from app.core.security import CurrentUser

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# PDF Upload
# ---------------------------------------------------------------------------

async def upload_pdf(file, current_user: CurrentUser) -> dict:
    """
    Save an uploaded PDF to the configured storage backend.

    local: ./uploads/{tenant_id}/{original_filename}
    r2:    diagrams/{tenant_id}/pdfs/{original_filename}  (R2 public URL returned)

    Returns {"path": "<value to pass as question_pdf_path>", "filename": "...", "size_bytes": N}
    """
    import io
    import uuid as _uuid
    from pathlib import Path
    from fastapi import HTTPException, status as _status
    from pipeline.config import get_pipeline_settings

    filename = (file.filename or "upload.pdf").lower()
    if not filename.endswith(".pdf"):
        raise HTTPException(
            status_code=_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Only .pdf files are accepted.",
        )

    content = await file.read()
    size    = len(content)
    if size == 0:
        raise HTTPException(status_code=_status.HTTP_422_UNPROCESSABLE_ENTITY, detail="File is empty.")

    settings  = get_pipeline_settings()
    safe_name = f"{_uuid.uuid4().hex}_{Path(filename).name}"
    tenant_id = str(current_user.tenant_id) if current_user.tenant_id else "super"

    if settings.storage_backend.lower() == "r2":
        # Upload to Cloudflare R2
        import boto3
        client = boto3.client(
            "s3",
            endpoint_url=f"https://{settings.r2_account_id}.r2.cloudflarestorage.com",
            aws_access_key_id=settings.r2_access_key_id,
            aws_secret_access_key=settings.r2_secret_access_key,
            region_name="auto",
        )
        key = f"uploads/{tenant_id}/{safe_name}"
        client.upload_fileobj(
            io.BytesIO(content),
            settings.r2_bucket_name,
            key,
            ExtraArgs={"ContentType": "application/pdf"},
        )
        path = f"{settings.r2_public_url.rstrip('/')}/{key}"
    else:
        # Save to local uploads/ folder
        dest_dir = Path(settings.storage_base_path) / "uploads" / tenant_id
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / safe_name
        dest.write_bytes(content)
        path = str(dest)

    logger.info("upload_pdf tenant=%s filename=%s size=%d backend=%s path=%s",
                tenant_id, filename, size, settings.storage_backend, path)
    return {"path": path, "filename": filename, "size_bytes": size}


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _row_to_dict(row) -> dict:
    return dict(row._mapping)


def _paginate(rows: list, pagination: PageParams) -> dict:
    total = rows[0].total_count if rows else 0
    return {
        "total":     total,
        "page":      pagination.page,
        "page_size": pagination.page_size,
        "pages":     max(1, -(-total // pagination.page_size)),
    }


async def _dispatch_ingestion_task(job_id: UUID, tenant_id: str, user_id: str) -> str:
    """
    Dispatch an ingestion job to the Celery worker queue.
    Returns the Celery task ID.
    """
    from pipeline.celery_app import celery_app
    result = celery_app.send_task(
        "ingestion.process_job",
        args=[str(job_id), tenant_id, user_id],
        queue="ingestion",
    )
    logger.info("Dispatched ingestion job %s → Celery task %s", job_id, result.id)
    return result.id


async def _fetch_jobs_for_set(
    session: AsyncSession,
    set_id: UUID,
) -> list[IngestionJobResponse]:
    result = await session.execute(
        text("""
            SELECT
                j.id, j.set_id, j.document_type, j.status, j.current_stage,
                j.retry_count, j.questions_extracted, j.questions_ingested,
                j.page_count, j.celery_task_id, j.started_at, j.completed_at,
                j.total_duration_ms, j.created_at, j.updated_at,
                COALESCE(jsonb_array_length(j.completed_stages), 0) AS completed_stages_count,
                COUNT(e.id) AS error_count
            FROM ingestion_jobs j
            LEFT JOIN ingestion_errors e ON e.job_id = j.id
            WHERE j.set_id = :set_id
            GROUP BY j.id
            ORDER BY j.created_at ASC
        """),
        {"set_id": str(set_id)},
    )
    return [
        IngestionJobResponse.model_validate(_row_to_dict(row))
        for row in result.fetchall()
    ]


# ---------------------------------------------------------------------------
# create_ingestion_set
# ---------------------------------------------------------------------------

async def create_ingestion_set(
    session: AsyncSession,
    current_user: CurrentUser,
    request: CreateIngestionSetRequest,
) -> IngestionSetDetailResponse:
    # 1. Create the ingestion set
    set_result = await session.execute(
        text("""
            INSERT INTO ingestion_sets (
                tenant_id, set_name, paper_type, source_format,
                question_pdf_path, answer_key_pdf_path, solutions_pdf_path,
                notes, status, created_by
            ) VALUES (
                :tenant_id, :set_name,
                CAST(:paper_type   AS ingestion_paper_type_enum),
                CAST(:source_format AS source_format_enum),
                :question_pdf_path, :answer_key_pdf_path, :solutions_pdf_path,
                :notes, 'PENDING', :user_id
            )
            RETURNING
                id, tenant_id, set_name, paper_type, source_format,
                question_pdf_path, answer_key_pdf_path, solutions_pdf_path,
                source_hash, status, notes, is_deleted, created_by, created_at, updated_at
        """),
        {
            "tenant_id":           str(current_user.tenant_id) if current_user.tenant_id else None,
            "set_name":            request.set_name,
            "paper_type":          request.paper_type.value,
            "source_format":       request.source_format.value,
            "question_pdf_path":   request.question_pdf_path,
            "answer_key_pdf_path": request.answer_key_pdf_path,
            "solutions_pdf_path":  request.solutions_pdf_path,
            "notes":               request.notes,
            "user_id":             str(current_user.user_id),
        },
    )
    set_row = set_result.fetchone()
    if set_row is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create ingestion set",
        )
    set_data = _row_to_dict(set_row)
    set_id   = set_data["id"]

    # 2. Create one job per PDF
    documents: list[tuple[str, str]] = [("QUESTION_PAPER", request.question_pdf_path)]
    if request.answer_key_pdf_path:
        documents.append(("ANSWER_KEY", request.answer_key_pdf_path))
    if request.solutions_pdf_path:
        documents.append(("SOLUTIONS", request.solutions_pdf_path))

    created_jobs: list[IngestionJobResponse] = []
    for doc_type, file_path in documents:
        job_result = await session.execute(
            text("""
                INSERT INTO ingestion_jobs (
                    set_id, tenant_id, document_type, file_path, status
                ) VALUES (
                    :set_id, :tenant_id,
                    CAST(:document_type AS ingestion_document_type_enum),
                    :file_path, 'PENDING'
                )
                RETURNING
                    id, set_id, document_type, file_path, status, current_stage,
                    retry_count, questions_extracted, questions_ingested, page_count,
                    celery_task_id, completed_stages, stage_results,
                    started_at, completed_at, total_duration_ms, created_at, updated_at
            """),
            {
                "set_id":        str(set_id),
                "tenant_id":     str(current_user.tenant_id) if current_user.tenant_id else None,
                "document_type": doc_type,
                "file_path":     file_path,
            },
        )
        job_row  = job_result.fetchone()
        job_data = _row_to_dict(job_row)
        created_jobs.append(
            IngestionJobResponse.model_validate({**job_data, "completed_stages_count": 0, "error_count": 0})
        )
        logger.info("Created ingestion job: set_id=%s job_id=%s type=%s", set_id, job_data["id"], doc_type)

    # 3. Dispatch to Celery
    tenant_id_str = str(current_user.tenant_id) if current_user.tenant_id else ""
    user_id_str   = str(current_user.user_id)
    for job in created_jobs:
        await _dispatch_ingestion_task(job.id, tenant_id_str, user_id_str)

    logger.info("Ingestion set created: %s (%r) by %s", set_id, request.set_name, current_user.user_id)

    return IngestionSetDetailResponse.model_validate({**set_data, "jobs": created_jobs})


# ---------------------------------------------------------------------------
# trigger_ingestion_set
# ---------------------------------------------------------------------------

async def trigger_ingestion_set(
    session: AsyncSession,
    set_id:  UUID,
) -> IngestionSetDetailResponse:
    """
    Dispatch all PENDING jobs in an ingestion set to the Celery queue.
    Idempotent — already RUNNING/COMPLETE jobs are skipped.
    """
    # Fetch pending jobs with tenant_id + created_by (user_id) from the set
    result = await session.execute(
        text("""
            SELECT j.id AS job_id, j.tenant_id, s.created_by AS user_id
            FROM ingestion_jobs j
            JOIN ingestion_sets s ON s.id = j.set_id
            WHERE j.set_id = :set_id AND j.status = 'PENDING'
        """),
        {"set_id": str(set_id)},
    )
    rows = result.fetchall()

    if not rows:
        logger.info("trigger_ingestion_set: no PENDING jobs for set %s", set_id)
    else:
        for row in rows:
            celery_task_id = await _dispatch_ingestion_task(
                job_id=row.job_id,
                tenant_id=str(row.tenant_id),
                user_id=str(row.user_id),
            )
            if celery_task_id:
                await session.execute(
                    text("""
                        UPDATE ingestion_jobs
                        SET celery_task_id = :celery_task_id,
                            status = 'RUNNING',
                            started_at = NOW()
                        WHERE id = :job_id
                    """),
                    {"celery_task_id": celery_task_id, "job_id": str(row.job_id)},
                )
        logger.info("trigger_ingestion_set: dispatched %d jobs for set %s", len(rows), set_id)

    return await get_ingestion_set(session, set_id)


# ---------------------------------------------------------------------------
# list_ingestion_sets
# ---------------------------------------------------------------------------

async def list_ingestion_sets(
    session:       AsyncSession,
    pagination:    PageParams,
    status_filter: Optional[str] = None,
) -> PaginatedResponse[IngestionSetResponse]:
    conditions = ["iset.is_deleted = FALSE"]
    params: dict = {"limit": pagination.limit, "offset": pagination.offset}

    if status_filter:
        conditions.append("iset.status = CAST(:status AS ingestion_set_status_enum)")
        params["status"] = status_filter

    where = " AND ".join(conditions)

    result = await session.execute(
        text(f"""
            SELECT
                iset.id, iset.set_name, iset.paper_type, iset.source_format,
                iset.status, iset.source_hash, iset.notes,
                iset.question_pdf_path, iset.answer_key_pdf_path, iset.solutions_pdf_path,
                iset.created_by, iset.created_at, iset.updated_at,
                COUNT(j.id)                                       AS total_jobs,
                COUNT(j.id) FILTER (WHERE j.status = 'COMPLETE') AS jobs_complete,
                COUNT(j.id) FILTER (WHERE j.status = 'FAILED')   AS jobs_failed,
                COUNT(j.id) FILTER (WHERE j.status = 'RUNNING')  AS jobs_running,
                COUNT(j.id) FILTER (WHERE j.status = 'PENDING')  AS jobs_pending,
                COUNT(*) OVER ()                                   AS total_count
            FROM ingestion_sets iset
            LEFT JOIN ingestion_jobs j ON j.set_id = iset.id
            WHERE {where}
            GROUP BY iset.id
            ORDER BY iset.created_at DESC
            LIMIT :limit OFFSET :offset
        """),
        params,
    )

    rows  = result.fetchall()
    items = [IngestionSetResponse.model_validate(_row_to_dict(r)) for r in rows]
    return PaginatedResponse[IngestionSetResponse](items=items, **_paginate(rows, pagination))


# ---------------------------------------------------------------------------
# get_ingestion_set
# ---------------------------------------------------------------------------

async def get_ingestion_set(
    session: AsyncSession,
    set_id:  UUID,
) -> IngestionSetDetailResponse:
    result = await session.execute(
        text("""
            SELECT
                id, set_name, paper_type, source_format, status,
                source_hash, notes, question_pdf_path, answer_key_pdf_path,
                solutions_pdf_path, created_by, created_at, updated_at
            FROM ingestion_sets
            WHERE id = :set_id AND is_deleted = FALSE
        """),
        {"set_id": str(set_id)},
    )
    row = result.fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Ingestion set {set_id} not found")

    set_data = _row_to_dict(row)
    jobs     = await _fetch_jobs_for_set(session, set_id)
    return IngestionSetDetailResponse.model_validate({**set_data, "jobs": jobs})


# ---------------------------------------------------------------------------
# list_ingestion_jobs
# ---------------------------------------------------------------------------

async def list_ingestion_jobs(
    session:       AsyncSession,
    pagination:    PageParams,
    set_id:        Optional[UUID] = None,
    status_filter: Optional[str]  = None,
    doc_type:      Optional[str]  = None,
) -> PaginatedResponse[IngestionJobResponse]:
    conditions: list[str] = []
    params: dict = {"limit": pagination.limit, "offset": pagination.offset}

    if set_id:
        conditions.append("j.set_id = :set_id")
        params["set_id"] = str(set_id)
    if status_filter:
        conditions.append("j.status = CAST(:status AS ingestion_job_status_enum)")
        params["status"] = status_filter
    if doc_type:
        conditions.append("j.document_type = CAST(:doc_type AS ingestion_document_type_enum)")
        params["doc_type"] = doc_type

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    result = await session.execute(
        text(f"""
            SELECT
                j.id, j.set_id, j.document_type, j.status, j.current_stage,
                j.retry_count, j.questions_extracted, j.questions_ingested,
                j.page_count, j.celery_task_id, j.started_at, j.completed_at,
                j.total_duration_ms, j.created_at, j.updated_at,
                COALESCE(jsonb_array_length(j.completed_stages), 0) AS completed_stages_count,
                COUNT(e.id)     AS error_count,
                COUNT(*) OVER() AS total_count
            FROM ingestion_jobs j
            LEFT JOIN ingestion_errors e ON e.job_id = j.id
            {where}
            GROUP BY j.id
            ORDER BY j.created_at DESC
            LIMIT :limit OFFSET :offset
        """),
        params,
    )

    rows  = result.fetchall()
    items = [IngestionJobResponse.model_validate(_row_to_dict(r)) for r in rows]
    return PaginatedResponse[IngestionJobResponse](items=items, **_paginate(rows, pagination))


# ---------------------------------------------------------------------------
# get_ingestion_job
# ---------------------------------------------------------------------------

async def get_ingestion_job(
    session: AsyncSession,
    job_id:  UUID,
) -> IngestionJobDetailResponse:
    result = await session.execute(
        text("""
            SELECT
                j.id, j.set_id, j.document_type, j.file_path, j.status, j.current_stage,
                j.retry_count, j.questions_extracted, j.questions_ingested, j.page_count,
                j.completed_stages, j.stage_results, j.celery_task_id,
                j.started_at, j.completed_at, j.total_duration_ms, j.created_at, j.updated_at,
                COALESCE(jsonb_array_length(j.completed_stages), 0) AS completed_stages_count,
                COUNT(e.id) AS error_count
            FROM ingestion_jobs j
            LEFT JOIN ingestion_errors e ON e.job_id = j.id
            WHERE j.id = :job_id
            GROUP BY j.id
        """),
        {"job_id": str(job_id)},
    )
    row = result.fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Ingestion job {job_id} not found")
    return IngestionJobDetailResponse.model_validate(_row_to_dict(row))


# ---------------------------------------------------------------------------
# list_job_errors
# ---------------------------------------------------------------------------

async def list_job_errors(
    session:     AsyncSession,
    job_id:      UUID,
    pagination:  PageParams,
    is_resolved: Optional[bool] = None,
    stage:       Optional[str]  = None,
) -> PaginatedResponse[IngestionErrorResponse]:
    job_check = await session.execute(
        text("SELECT id FROM ingestion_jobs WHERE id = :job_id"),
        {"job_id": str(job_id)},
    )
    if job_check.fetchone() is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Ingestion job {job_id} not found")

    conditions: list[str] = ["job_id = :job_id"]
    params: dict = {"job_id": str(job_id), "limit": pagination.limit, "offset": pagination.offset}

    if is_resolved is not None:
        conditions.append("is_resolved = :is_resolved")
        params["is_resolved"] = is_resolved
    if stage:
        conditions.append("stage = CAST(:stage AS ingestion_stage_enum)")
        params["stage"] = stage

    where = "WHERE " + " AND ".join(conditions)

    result = await session.execute(
        text(f"""
            SELECT
                id, job_id, tenant_id, stage, page_number,
                retry_attempt, error_code, error_message,
                is_resolved, resolved_by, resolved_at, resolution_note,
                created_at, COUNT(*) OVER() AS total_count
            FROM ingestion_errors
            {where}
            ORDER BY created_at ASC
            LIMIT :limit OFFSET :offset
        """),
        params,
    )

    rows  = result.fetchall()
    items = [IngestionErrorResponse.model_validate(_row_to_dict(r)) for r in rows]
    return PaginatedResponse[IngestionErrorResponse](items=items, **_paginate(rows, pagination))


# ---------------------------------------------------------------------------
# retry_ingestion_job
# ---------------------------------------------------------------------------

async def retry_ingestion_job(
    session:      AsyncSession,
    job_id:       UUID,
    current_user: CurrentUser,
) -> IngestionJobResponse:
    result = await session.execute(
        text("""
            UPDATE ingestion_jobs
            SET
                status            = 'PENDING',
                current_stage     = NULL,
                celery_task_id    = NULL,
                started_at        = NULL,
                completed_at      = NULL,
                total_duration_ms = NULL,
                retry_count       = retry_count + 1,
                updated_at        = NOW()
            WHERE id = :job_id AND status = 'FAILED'
            RETURNING
                id, set_id, document_type, status, current_stage,
                retry_count, questions_extracted, questions_ingested,
                page_count, celery_task_id, started_at, completed_at,
                total_duration_ms, created_at, updated_at,
                COALESCE(jsonb_array_length(completed_stages), 0) AS completed_stages_count
        """),
        {"job_id": str(job_id)},
    )
    row = result.fetchone()

    if row is None:
        check = await session.execute(
            text("SELECT status FROM ingestion_jobs WHERE id = :job_id"),
            {"job_id": str(job_id)},
        )
        existing = check.fetchone()
        if existing is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Ingestion job {job_id} not found")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Job {job_id} cannot be retried — current status is '{existing.status}'. "
                "Only FAILED jobs can be retried."
            ),
        )

    job_data = _row_to_dict(row)
    job_data["error_count"] = 0

    logger.info("Ingestion job %s queued for retry (attempt %d) by user %s", job_id, job_data["retry_count"], current_user.user_id)
    await _dispatch_ingestion_task(job_id)

    return IngestionJobResponse.model_validate(job_data)


# ---------------------------------------------------------------------------
# resolve_ingestion_error
# ---------------------------------------------------------------------------

async def resolve_ingestion_error(
    session:      AsyncSession,
    error_id:     UUID,
    request:      ResolveErrorRequest,
    current_user: CurrentUser,
) -> IngestionErrorResponse:
    result = await session.execute(
        text("""
            UPDATE ingestion_errors
            SET
                is_resolved     = TRUE,
                resolved_by     = :resolved_by,
                resolved_at     = NOW(),
                resolution_note = :resolution_note
            WHERE id = :error_id AND is_resolved = FALSE
            RETURNING
                id, job_id, tenant_id, stage, page_number,
                retry_attempt, error_code, error_message,
                is_resolved, resolved_by, resolved_at, resolution_note, created_at
        """),
        {
            "error_id":        str(error_id),
            "resolved_by":     str(current_user.user_id),
            "resolution_note": request.resolution_note,
        },
    )
    row = result.fetchone()

    if row is None:
        check = await session.execute(
            text("SELECT is_resolved FROM ingestion_errors WHERE id = :error_id"),
            {"error_id": str(error_id)},
        )
        existing = check.fetchone()
        if existing is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Ingestion error {error_id} not found")
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Error {error_id} is already resolved")

    logger.info("Ingestion error %s resolved by user %s", error_id, current_user.user_id)
    return IngestionErrorResponse.model_validate(_row_to_dict(row))
