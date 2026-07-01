"""
Stage 1 — PRE_PROCESSING

Responsibilities:
  1. Validate the PDF file exists and is within the configured size limit.
  2. Compute SHA-256 hash of the raw file bytes (used for deduplication).
  3. Check ingestion_sets for a prior successful ingestion of the same file.
  4. Verify the PDF is readable (not password-protected, not corrupted).
  5. Extract page count and per-page dimensions.
  6. Persist page_count to ingestion_jobs immediately (monitoring visibility).

Returns (stored in stage_results["PRE_PROCESSING"]):
    file_size_bytes : int
    page_count      : int
    source_hash     : str  — SHA-256 hex digest of the PDF
    page_dimensions : list[dict]  — [{page: 1, width: N, height: N}, ...]
    prior_duplicate : str | None  — set_id of a prior complete ingestion, if any
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any

import pdfplumber
from sqlalchemy import text
from sqlalchemy.orm import Session

from pipeline.base_stage import BaseStage
from pipeline.config import get_pipeline_settings
from pipeline.exceptions import PipelineStageError
from pipeline.models import IngestionJob

logger = logging.getLogger(__name__)


def _sha256(path: Path) -> str:
    """Compute SHA-256 hex digest by streaming the file in 64 KB chunks."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65_536), b""):
            h.update(chunk)
    return h.hexdigest()


class PreProcessingStage(BaseStage):
    stage_name = "PRE_PROCESSING"

    def execute(self, session: Session, job: IngestionJob, **ctx: Any) -> dict:
        settings  = get_pipeline_settings()
        file_path = Path(job.file_path)

        # ── 1. File exists ────────────────────────────────────────────────
        if not file_path.exists():
            raise PipelineStageError(
                f"PDF not found at path: {file_path}",
                context={"file_path": str(file_path)},
            )

        # ── 2. Size check ─────────────────────────────────────────────────
        file_size_bytes = file_path.stat().st_size
        file_size_mb    = file_size_bytes / (1024 * 1024)

        if file_size_mb > settings.pdf_max_size_mb:
            raise PipelineStageError(
                f"PDF exceeds size limit ({file_size_mb:.1f} MB > {settings.pdf_max_size_mb} MB). "
                f"Split the document and re-ingest.",
                context={
                    "file_size_mb": round(file_size_mb, 2),
                    "limit_mb":     settings.pdf_max_size_mb,
                },
            )

        # ── 3. SHA-256 hash ───────────────────────────────────────────────
        logger.info(
            "stage=%s job=%s computing SHA-256 for %s",
            self.stage_name, job.id, file_path.name,
        )
        source_hash = _sha256(file_path)

        # ── 4. Duplicate check (warn, do not block) ───────────────────────
        # If this exact file was already ingested successfully by this tenant,
        # log a warning but continue — operator may be intentionally re-ingesting.
        dup = session.execute(
            text("""
                SELECT id, set_name
                FROM   ingestion_sets
                WHERE  tenant_id   = :tenant_id
                  AND  source_hash = :hash
                  AND  status      = 'COMPLETE'
                  AND  is_deleted  = FALSE
                  AND  id         != :set_id
                LIMIT 1
            """),
            {
                "tenant_id": str(job.tenant_id),
                "hash":      source_hash,
                "set_id":    str(job.set_id),
            },
        ).fetchone()

        if dup:
            logger.warning(
                "stage=%s job=%s hash=%s matches completed set_id=%s ('%s') — "
                "proceeding with re-ingestion",
                self.stage_name, job.id, source_hash[:12], dup.id, dup.set_name,
            )

        # ── 5. Persist hash to ingestion_sets ────────────────────────────
        session.execute(
            text("""
                UPDATE ingestion_sets
                SET source_hash = :hash, updated_at = NOW()
                WHERE id = :set_id
            """),
            {"hash": source_hash, "set_id": str(job.set_id)},
        )

        # ── 6. Open PDF, verify readable, extract metadata ────────────────
        logger.info("stage=%s job=%s opening PDF with pdfplumber", self.stage_name, job.id)
        try:
            with pdfplumber.open(file_path) as pdf:
                if pdf.metadata.get("Encrypt"):
                    raise PipelineStageError(
                        "PDF is password-protected. Remove the password before ingesting.",
                        context={"file_path": str(file_path)},
                    )

                page_count = len(pdf.pages)
                if page_count == 0:
                    raise PipelineStageError("PDF contains zero pages.")

                page_dimensions = [
                    {
                        "page":   i + 1,
                        "width":  float(page.width),
                        "height": float(page.height),
                    }
                    for i, page in enumerate(pdf.pages)
                ]

        except PipelineStageError:
            raise
        except Exception as exc:
            raise PipelineStageError(
                f"PDF could not be opened: {exc}",
                context={"file_path": str(file_path)},
            ) from exc

        # ── 7. Persist page_count to ingestion_jobs ───────────────────────
        session.execute(
            text("""
                UPDATE ingestion_jobs
                SET page_count = :page_count, updated_at = NOW()
                WHERE id = :job_id
            """),
            {"page_count": page_count, "job_id": str(job.id)},
        )

        logger.info(
            "stage=%s job=%s pages=%d size_mb=%.2f hash=%s",
            self.stage_name, job.id, page_count, file_size_mb, source_hash[:12],
        )

        return {
            "file_size_bytes": file_size_bytes,
            "page_count":      page_count,
            "source_hash":     source_hash,
            "page_dimensions": page_dimensions,
            "prior_duplicate": str(dup.id) if dup else None,
        }


PRE_PROCESSING = PreProcessingStage()
