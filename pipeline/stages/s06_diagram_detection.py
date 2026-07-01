"""
Stage 6 — DIAGRAM_DETECTION

Finds, crops, and saves diagram images embedded in the PDF.

Detection sources (per page):
  1. Embedded image objects — `page.images` collected by Stage 2 TEXT_EXTRACTION.
  2. Large filled rectangles — `page.rects` from Stage 2. Large rectangle
     outlines often frame hand-drawn or pasted diagrams in memory-based PDFs.

Crop pipeline:
  - Page is rendered as a PIL Image at 150 DPI via pdfplumber's to_image().
  - pdfplumber coordinates (points) are scaled to pixels.
  - Crops below `diagram_min_area_px` (from pipeline settings) are discarded.
  - Crops are saved via the configured storage backend (see below).
  - If page rendering fails, bounding boxes are still recorded (cropped=False).

Storage backends (controlled by STORAGE_BACKEND env var):
  local (default)
      Saved to: {STORAGE_BASE_PATH}/diagrams/{tenant_id}/{job_id}/{uuid}.png
      storage_path stored in DB: diagrams/{tenant_id}/{job_id}/{uuid}.png
      Served via: a static-file mount or nginx in your deployment.

  r2
      Cropped to an in-memory BytesIO buffer (no disk write).
      Uploaded to Cloudflare R2 (S3-compatible) using boto3.
      Object key: diagrams/{tenant_id}/{job_id}/{uuid}.png
      storage_path stored in DB: full public URL
          {R2_PUBLIC_URL}/diagrams/{tenant_id}/{job_id}/{uuid}.png
      Requires env vars: R2_ACCOUNT_ID, R2_ACCESS_KEY_ID,
                         R2_SECRET_ACCESS_KEY, R2_BUCKET_NAME, R2_PUBLIC_URL.

link_confidence heuristic (0.0–1.0):
  - Words found immediately above the diagram → 0.80 base
  - Words found immediately below (caption)   → 0.65 base
  - Isolated diagram with no nearby words     → 0.50 base
  - Bonus +0.05 if diagram is not in footer region (< 85 % page height)

NOTE: question_ids do not exist at this stage.
      Diagram rows are created in Stage 12 (WRITE_TO_POSTGRESQL) using
      the asset_ids and storage_paths produced here.
"""
from __future__ import annotations

import io
import logging
import uuid
from pathlib import Path
from typing import Any

import pdfplumber
from sqlalchemy.orm import Session

from pipeline.base_stage import BaseStage
from pipeline.config import PipelineSettings, get_pipeline_settings
from pipeline.exceptions import PipelineStageError, StorageError
from pipeline.models import IngestionJob

logger = logging.getLogger(__name__)

_RENDER_DPI        = 150
_PT_TO_PX          = _RENDER_DPI / 72
_RECT_AREA_MULT    = 4          # rects must be 4× image min_area to qualify


# ── link_confidence ────────────────────────────────────────────────────────────

def _link_confidence(bbox: dict, page_words: list[dict], page_h: float) -> float:
    d_y0 = bbox["y0"]
    d_y1 = bbox["y1"]
    above = [w for w in page_words if w["y1"] <= d_y0 and (d_y0 - w["y1"]) < 40]
    below = [w for w in page_words if w["y0"] >= d_y1 and (w["y0"] - d_y1) < 40]
    base  = 0.80 if above else (0.65 if below else 0.50)
    if d_y1 < page_h * 0.85:
        base = min(base + 0.05, 1.0)
    return round(base, 3)


# ── Storage backends ──────────────────────────────────────────────────────────

class _LocalBackend:
    """
    Saves crop PNGs to the local filesystem.
    storage_path → relative key stored in DB; served by your web server.
    """

    def __init__(self, settings: PipelineSettings, tenant_id: str, job_id: str) -> None:
        self._out_dir  = (
            Path(settings.storage_base_path)
            / "diagrams"
            / tenant_id
            / job_id
        )
        self._base_key = f"diagrams/{tenant_id}/{job_id}"
        try:
            self._out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise StorageError(
                f"Cannot create diagram directory: {exc}",
                context={"path": str(self._out_dir)},
            )

    def save(self, asset_id: str, image_buf: io.BytesIO) -> tuple[str, int]:
        """Returns (storage_path, file_size_bytes)."""
        dest = self._out_dir / f"{asset_id}.png"
        data = image_buf.getvalue()
        dest.write_bytes(data)
        return f"{self._base_key}/{asset_id}.png", len(data)


class _R2Backend:
    """
    Uploads crop PNGs to Cloudflare R2 (S3-compatible) using boto3.
    storage_path → full public URL stored in DB.
    """

    def __init__(self, settings: PipelineSettings, tenant_id: str, job_id: str) -> None:
        missing = [
            v for v in ("r2_account_id", "r2_access_key_id",
                        "r2_secret_access_key", "r2_bucket_name", "r2_public_url")
            if not getattr(settings, v)
        ]
        if missing:
            raise StorageError(
                "STORAGE_BACKEND=r2 but required env vars are missing",
                context={"missing": missing},
            )

        import boto3
        self._client = boto3.client(
            "s3",
            endpoint_url=f"https://{settings.r2_account_id}.r2.cloudflarestorage.com",
            aws_access_key_id=settings.r2_access_key_id,
            aws_secret_access_key=settings.r2_secret_access_key,
            region_name="auto",
        )
        self._bucket     = settings.r2_bucket_name
        self._public_url = settings.r2_public_url.rstrip("/")
        self._key_prefix = f"diagrams/{tenant_id}/{job_id}"

    def save(self, asset_id: str, image_buf: io.BytesIO) -> tuple[str, int]:
        """Returns (public_url, file_size_bytes)."""
        key  = f"{self._key_prefix}/{asset_id}.png"
        data = image_buf.getvalue()
        image_buf.seek(0)
        self._client.upload_fileobj(
            image_buf,
            self._bucket,
            key,
            ExtraArgs={"ContentType": "image/png"},
        )
        return f"{self._public_url}/{key}", len(data)


def _make_backend(settings: PipelineSettings, tenant_id: str, job_id: str):
    backend = settings.storage_backend.lower()
    if backend == "r2":
        return _R2Backend(settings, tenant_id, job_id)
    if backend == "local":
        return _LocalBackend(settings, tenant_id, job_id)
    raise StorageError(
        f"Unknown STORAGE_BACKEND: {backend!r}. Valid values: 'local', 'r2'",
        context={"storage_backend": backend},
    )


# ── Stage ─────────────────────────────────────────────────────────────────────

class DiagramDetectionStage(BaseStage):
    stage_name = "DIAGRAM_DETECTION"

    def execute(self, session: Session, job: IngestionJob, **ctx: Any) -> dict:
        settings         = get_pipeline_settings()
        layout_result    = ctx.get("LAYOUT_ANALYSIS", {})
        structured_pages = layout_result.get("structured_pages", [])

        storage = _make_backend(settings, str(job.tenant_id), str(job.id))

        detected:    list[dict] = []
        uncroppable: int        = 0

        try:
            with pdfplumber.open(job.file_path) as pdf:
                for page_data in structured_pages:
                    page_num   = page_data["page_number"]
                    page       = pdf.pages[page_num - 1]
                    page_words = page_data.get("words", [])
                    page_h     = page_data["height"]
                    min_area   = settings.diagram_min_area_px

                    # ── Collect candidate bounding boxes ──────────────────
                    candidates: list[dict] = []

                    for img in page_data.get("images", []):
                        w_pt    = img["x1"] - img["x0"]
                        h_pt    = img["y1"] - img["y0"]
                        area_px = (w_pt * _PT_TO_PX) * (h_pt * _PT_TO_PX)
                        if area_px >= min_area:
                            candidates.append({**img, "kind": "IMAGE"})

                    for rect in page_data.get("rects", []):
                        area_px = (rect["width"] * _PT_TO_PX) * (rect["height"] * _PT_TO_PX)
                        if area_px >= min_area * _RECT_AREA_MULT:
                            candidates.append({
                                "x0": rect["x0"], "y0": rect["y0"],
                                "x1": rect["x1"], "y1": rect["y1"],
                                "kind": "RECT",
                            })

                    if not candidates:
                        continue

                    # ── Render page once for all crops ────────────────────
                    pil_page    = None
                    rendered_ok = False
                    try:
                        pil_page    = page.to_image(resolution=_RENDER_DPI).original
                        rendered_ok = True
                    except Exception as render_exc:
                        logger.warning(
                            "stage=%s job=%s page=%d render_failed=%s — bbox only",
                            self.stage_name, job.id, page_num, render_exc,
                        )

                    # ── Crop and store each candidate ─────────────────────
                    for cand in candidates:
                        asset_id       = str(uuid.uuid4())
                        conf           = _link_confidence(cand, page_words, page_h)
                        file_size      = None
                        width_px       = None
                        height_px      = None
                        crop_succeeded = False
                        storage_path   = f"diagrams/{job.tenant_id}/{job.id}/{asset_id}.png"

                        if rendered_ok and pil_page is not None:
                            try:
                                iw, ih = pil_page.size
                                x0 = max(0, min(int(cand["x0"] * _PT_TO_PX), iw))
                                y0 = max(0, min(int(cand["y0"] * _PT_TO_PX), ih))
                                x1 = max(0, min(int(cand["x1"] * _PT_TO_PX), iw))
                                y1 = max(0, min(int(cand["y1"] * _PT_TO_PX), ih))

                                if x1 <= x0 or y1 <= y0:
                                    logger.warning(
                                        "stage=%s job=%s page=%d zero-size crop — skipping",
                                        self.stage_name, job.id, page_num,
                                    )
                                    uncroppable += 1
                                    continue

                                crop = pil_page.crop((x0, y0, x1, y1))
                                width_px, height_px = crop.size

                                # Encode to in-memory buffer (works for both backends)
                                buf = io.BytesIO()
                                crop.save(buf, format="PNG", optimize=True)
                                buf.seek(0)

                                storage_path, file_size = storage.save(asset_id, buf)
                                crop_succeeded = True

                            except StorageError:
                                raise
                            except Exception as crop_exc:
                                logger.warning(
                                    "stage=%s job=%s page=%d crop_error=%s",
                                    self.stage_name, job.id, page_num, crop_exc,
                                )
                                uncroppable += 1
                        else:
                            uncroppable += 1

                        detected.append({
                            "asset_id":        asset_id,
                            "page_number":     page_num,
                            "storage_path":    storage_path,
                            "bounding_box": {
                                "x0": cand["x0"], "y0": cand["y0"],
                                "x1": cand["x1"], "y1": cand["y1"],
                            },
                            "kind":            cand["kind"],
                            "link_confidence": conf,
                            "file_size_bytes": file_size,
                            "width_px":        width_px,
                            "height_px":       height_px,
                            "cropped":         crop_succeeded,
                        })

        except StorageError:
            raise
        except Exception as exc:
            raise PipelineStageError(
                f"Diagram detection failed: {exc}",
                context={"file_path": job.file_path},
            ) from exc

        cropped_count = sum(1 for d in detected if d["cropped"])
        logger.info(
            "stage=%s job=%s backend=%s diagrams=%d cropped=%d uncroppable=%d",
            self.stage_name, job.id, settings.storage_backend,
            len(detected), cropped_count, uncroppable,
        )

        return {
            "detected_diagrams": detected,
            "total_diagrams":    len(detected),
            "uncroppable":       uncroppable,
        }


DIAGRAM_DETECTION = DiagramDetectionStage()
