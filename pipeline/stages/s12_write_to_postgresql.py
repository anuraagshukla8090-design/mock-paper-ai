"""
Stage 12 — WRITE_TO_POSTGRESQL

Persists all non-duplicate questions and their related records to PostgreSQL.

For each question where routing_decision != "SKIP_DUPLICATE":
    1. Question              — core record
    2. QuestionMetadata      — chapter/topic/difficulty/confidence scores
    3. QuestionSource        — exam_name, source_type, is_memory_based
    4. AnswerKey             — correct_options / integer_answer (if found)
    5. Diagram(s)            — one row per diagram detected on this question's page
    6. ReviewQueue entry(s)  — one per review category (if HUMAN_REVIEW / REJECT)

Commit strategy:
    Questions are committed in sub-batches of COMMIT_EVERY (20). This gives
    real-time progress visibility in the monitoring API and ensures partial
    progress survives a mid-stage failure. On retry, the content_hash check
    (same job_id + tenant_id + hash) prevents re-writing already-committed
    questions.

Exam name heuristic:
    MEMORY_BASED papers don't carry an explicit exam_name field.
    We infer from set_name keywords (JEE ADVANCED, JEE MAIN, NEET, CUET).
    Default: COACHING_SPECIFIC.

Diagram assignment:
    Diagrams detected on a page are assigned to the last question that
    started on that page (or, if none, to the last question on the
    preceding page). This is a conservative heuristic — reviewers can
    re-assign in the review queue.

NOTE: content_hash requires migration 0002:
    ALTER TABLE questions ADD COLUMN content_hash TEXT;
    CREATE INDEX idx_questions_content_hash ON questions(tenant_id, content_hash)
    WHERE is_deleted = FALSE;
"""
from __future__ import annotations

import hashlib
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from pipeline.base_stage import BaseStage
from pipeline.models import (
    AnswerKey,
    Diagram,
    IngestionJob,
    IngestionSet,
    Question,
    QuestionMetadata,
    QuestionSource,
    ReviewQueue,
)

logger = logging.getLogger(__name__)

COMMIT_EVERY = 20   # questions per sub-batch commit

_NORM_RE = re.compile(r"[^a-z0-9 ]")
_WS_RE   = re.compile(r"\s+")


def _content_hash(text_str: str) -> str:
    clean = _WS_RE.sub(" ", _NORM_RE.sub("", text_str.lower())).strip()
    return hashlib.sha256(clean.encode()).hexdigest()


def _infer_exam_name(set_name: str) -> str:
    u = set_name.upper()
    if "JEE ADVANCED" in u or "IIT JEE" in u:
        return "JEE_ADVANCED"
    if "JEE MAIN" in u or "JEE MAINS" in u:
        return "JEE_MAIN"
    if "NEET" in u:
        return "NEET"
    if "CUET" in u:
        return "CUET"
    return "COACHING_SPECIFIC"


def _load_sla_hours(session: Session, tenant_id: str) -> int:
    row = session.execute(
        text("SELECT review_sla_hours FROM tenant_settings WHERE tenant_id = :tid LIMIT 1"),
        {"tid": tenant_id},
    ).fetchone()
    return int(row.review_sla_hours) if row else 48


def _build_diagram_page_map(detected_diagrams: list[dict]) -> dict[int, list[dict]]:
    """Group diagrams by page_number for quick lookup."""
    m: dict[int, list[dict]] = {}
    for d in detected_diagrams:
        m.setdefault(d["page_number"], []).append(d)
    return m


def _page_quality_for_question(q: dict, structured_pages: list[dict]) -> float | None:
    """Return quality score for the page where this question starts."""
    pn = q.get("page_number")
    for pg in structured_pages:
        if pg["page_number"] == pn:
            return pg.get("quality")
    return None


class WriteToPostgreSQLStage(BaseStage):
    stage_name = "WRITE_TO_POSTGRESQL"

    def execute(self, session: Session, job: IngestionJob, **ctx: Any) -> dict:  # noqa: C901
        q_result          = ctx.get("QUESTION_DETECTION", {})
        questions         = q_result.get("detected_questions", [])
        answer_results    = ctx.get("ANSWER_EXTRACTION",   {}).get("answers", {})
        formula_results   = ctx.get("FORMULA_EXTRACTION",  {}).get("formula_results", {})
        metadata_results  = ctx.get("METADATA_EXTRACTION", {}).get("metadata_results", {})
        duplicate_results = ctx.get("DUPLICATE_CHECK",     {}).get("duplicate_results", {})
        routing_results   = ctx.get("CONFIDENCE_ROUTING",  {}).get("routing_results", {})
        diagram_results   = ctx.get("DIAGRAM_DETECTION",   {}).get("detected_diagrams", [])
        layout_result     = ctx.get("LAYOUT_ANALYSIS",     {})
        structured_pages  = layout_result.get("structured_pages", [])

        if not questions:
            return {"written_questions": [], "total_written": 0, "total_skipped": 0}

        # ── Load shared context ───────────────────────────────────────────
        ing_set    = session.get(IngestionSet, job.set_id)
        created_by = ing_set.created_by if ing_set else job.tenant_id
        set_name   = getattr(ing_set, "set_name", "") if ing_set else ""
        exam_name  = _infer_exam_name(set_name)
        sla_hours  = _load_sla_hours(session, str(job.tenant_id))
        diag_map   = _build_diagram_page_map(diagram_results)

        written_questions: list[dict] = []
        total_skipped = 0

        # ── Set questions_extracted BEFORE batch inserts ───────────────────
        # This must happen first so the check constraint
        # (questions_ingested <= questions_extracted) is never violated.
        total_to_write = len(questions) - sum(
            1 for q in questions
            if routing_results.get(q["question_number"], {}).get("write_status") == "SKIP"
        )
        session.execute(
            text("""
                UPDATE ingestion_jobs
                SET questions_extracted = :count,
                    updated_at          = NOW()
                WHERE id = :job_id
            """),
            {"count": total_to_write, "job_id": str(job.id)},
        )
        session.commit()

        # ── Process in sub-batches ────────────────────────────────────────
        for batch_start in range(0, len(questions), COMMIT_EVERY):
            batch        = questions[batch_start : batch_start + COMMIT_EVERY]
            batch_written = 0

            for q in batch:
                qnum    = q["question_number"]
                routing = routing_results.get(qnum, {})

                # Skip exact duplicates entirely
                if routing.get("write_status") == "SKIP":
                    total_skipped += 1
                    continue

                q_text   = q.get("question_text") or ""
                c_hash   = _content_hash(q_text)
                formula  = formula_results.get(qnum, {})
                meta     = metadata_results.get(qnum, {})
                answer   = answer_results.get(qnum, {})

                # ── Retry safety: skip if already committed in this job ────
                already = session.execute(
                    text("""
                        SELECT id FROM questions
                        WHERE tenant_id      = :tid
                          AND content_hash   = :hash
                          AND ingestion_job_id = :job_id
                          AND is_deleted     = FALSE
                        LIMIT 1
                    """),
                    {"tid": str(job.tenant_id), "hash": c_hash, "job_id": str(job.id)},
                ).fetchone()

                if already:
                    logger.info("stage=%s job=%s qnum=%s already written — skip (retry)", self.stage_name, job.id, qnum)
                    written_questions.append({
                        "qnum":         qnum,
                        "question_id":  str(already.id),
                        "write_status": routing.get("write_status", "PENDING_REVIEW"),
                    })
                    continue

                # ── 1. Question ───────────────────────────────────────────
                question_id = uuid.uuid4()

                # Sanitise options: must be a non-empty list or SQL NULL.
                # Python None → JSONB adapter may emit JSON null (IS NOT NULL),
                # which violates chk_q_integer_no_options. Force SQL NULL.
                raw_options = q.get("options")
                if isinstance(raw_options, list) and len(raw_options) > 0:
                    clean_options = raw_options
                else:
                    clean_options = None  # will be SQL NULL via Column nullable=True

                q_type = q.get("question_type", "SINGLE_CORRECT")

                # Guard constraint: INTEGER questions must NOT have options.
                # If a question has options but is typed INTEGER, reclassify it.
                if q_type == "INTEGER" and clean_options is not None:
                    q_type = "SINGLE_CORRECT"
                # Conversely, if INTEGER, ensure options is definitely NULL.
                if q_type == "INTEGER":
                    clean_options = None

                q_obj = Question(
                    id                    = question_id,
                    tenant_id             = job.tenant_id,
                    parent_question_id    = None,
                    sub_question_label    = q.get("sub_label"),
                    question_number       = qnum,
                    question_text         = q_text,
                    question_text_latex   = formula.get("question_text_latex"),
                    options               = clean_options,
                    question_type         = q_type,
                    subject               = meta.get("subject") or "Unknown",
                    has_diagram           = bool(diag_map.get(q.get("page_number"))),
                    has_formula           = formula.get("has_formula", False),
                    source_format         = "MEMORY_BASED",
                    language_code         = "en",
                    is_ai_generated       = False,
                    is_official_pyq       = False,
                    status                = routing.get("write_status", "PENDING_REVIEW"),
                    ingestion_job_id      = job.id,
                    page_number           = q.get("page_number"),
                    content_hash          = c_hash,
                    embedding_model_version = (
                        ctx.get("EMBEDDING_GENERATION", {})
                        .get("embeddings", {})
                        .get(qnum, {})
                        .get("embedding_model")
                    ),
                    embedded_at           = (
                        datetime.now(timezone.utc)
                        if qnum in ctx.get("EMBEDDING_GENERATION", {}).get("embeddings", {})
                        else None
                    ),
                    created_by            = created_by,
                )
                session.add(q_obj)
                # Flush so the question row exists before FK-referencing child rows
                session.flush()

                # ── 2. QuestionMetadata ───────────────────────────────────
                qm_obj = QuestionMetadata(
                    question_id                 = question_id,
                    tenant_id                   = job.tenant_id,
                    chapter                     = meta.get("chapter"),
                    topic                       = meta.get("topic"),
                    difficulty                  = meta.get("difficulty"),
                    latex_blocks                = formula.get("latex_blocks") or [],
                    chapter_confidence          = meta.get("chapter_confidence", 0.0),
                    topic_confidence            = meta.get("topic_confidence", 0.0),
                    difficulty_confidence       = meta.get("difficulty_confidence", 0.0),
                    answer_mapping_confidence   = answer.get("confidence", 0.0),
                    formula_confidence          = formula.get("formula_confidence", 0.0),
                    diagram_confidence          = 0.0,
                    diagram_link_confidence     = 0.0,
                    solution_mapping_confidence = 0.0,
                    question_confidence         = routing.get("composite_confidence", 0.0),
                    source_page_quality_score   = _page_quality_for_question(q, structured_pages),
                    routing_decision            = routing.get("routing_decision"),
                )
                session.add(qm_obj)

                # ── 3. QuestionSource ─────────────────────────────────────
                qs_obj = QuestionSource(
                    question_id      = question_id,
                    tenant_id        = job.tenant_id,
                    source_type      = "MEMORY_BASED",
                    exam_name        = exam_name,
                    exam_year        = None,
                    exam_paper       = None,
                    source_institute = None,
                    is_official_pyq  = False,
                    is_memory_based  = True,
                )
                session.add(qs_obj)

                # ── 4. AnswerKey ──────────────────────────────────────────
                if answer.get("correct_options") or answer.get("integer_answer") is not None:
                    ak_obj = AnswerKey(
                        question_id     = question_id,
                        tenant_id       = job.tenant_id,
                        correct_options = answer.get("correct_options"),
                        integer_answer  = answer.get("integer_answer"),
                        is_verified     = False,
                    )
                    session.add(ak_obj)

                # ── 5. Diagrams (page-level assignment) ───────────────────
                page_diags = diag_map.get(q.get("page_number"), [])
                best_link  = 0.0
                for diag in page_diags:
                    d_obj = Diagram(
                        question_id      = question_id,
                        tenant_id        = job.tenant_id,
                        storage_path     = diag["storage_path"],
                        page_number      = diag["page_number"],
                        bounding_box     = diag["bounding_box"],
                        file_size_bytes  = diag.get("file_size_bytes"),
                        width_px         = diag.get("width_px"),
                        height_px        = diag.get("height_px"),
                        link_confidence  = diag.get("link_confidence", 0.0),
                    )
                    session.add(d_obj)
                    best_link = max(best_link, diag.get("link_confidence", 0.0))

                # Back-fill diagram_link_confidence on QuestionMetadata
                if page_diags:
                    qm_obj.diagram_confidence      = 1.0 if any(d["cropped"] for d in page_diags) else 0.5
                    qm_obj.diagram_link_confidence = best_link

                # ── 6. ReviewQueue entries ────────────────────────────────
                categories = routing.get("review_categories", [])
                due_at     = datetime.now(timezone.utc) + timedelta(hours=sla_hours)
                for cat in categories:
                    rv_obj = ReviewQueue(
                        tenant_id        = job.tenant_id,
                        question_id      = question_id,
                        ingestion_job_id = job.id,
                        category         = cat,
                        status           = "PENDING",
                        due_at           = due_at,
                    )
                    session.add(rv_obj)

                written_questions.append({
                    "qnum":              qnum,
                    "question_id":       str(question_id),
                    "write_status":      routing.get("write_status", "PENDING_REVIEW"),
                    "review_categories": categories,
                })
                batch_written += 1

            # ── Sub-batch commit + progress update ────────────────────────
            if batch_written > 0:
                session.execute(
                    text("""
                        UPDATE ingestion_jobs
                        SET questions_ingested = questions_ingested + :n,
                            updated_at         = NOW()
                        WHERE id = :job_id
                    """),
                    {"n": batch_written, "job_id": str(job.id)},
                )
                session.commit()
                logger.info(
                    "stage=%s job=%s committed_batch=%d cumulative_written=%d",
                    self.stage_name, job.id, batch_written, len(written_questions),
                )

        logger.info(
            "stage=%s job=%s total_written=%d total_skipped=%d review_queue=%d",
            self.stage_name, job.id,
            len(written_questions), total_skipped,
            sum(len(w["review_categories"]) for w in written_questions),
        )

        return {
            "written_questions": written_questions,
            "total_written":     len(written_questions),
            "total_skipped":     total_skipped,
        }


WRITE_TO_POSTGRESQL = WriteToPostgreSQLStage()
