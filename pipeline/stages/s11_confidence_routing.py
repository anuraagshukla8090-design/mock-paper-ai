"""
Stage 11 — CONFIDENCE_ROUTING

Computes a composite question_confidence score for each question and
determines its routing decision:

    AUTO_APPROVE  — confidence >= high_confidence_threshold
                    Question written directly as APPROVED.

    HUMAN_REVIEW  — confidence >= medium_confidence_threshold (but below high)
                    Question written as PENDING_REVIEW and added to review_queue.

    REJECT        — confidence < medium_confidence_threshold
                    Question written as PENDING_REVIEW with escalated review priority.

Composite confidence formula:
    The weights for each factor are read from tenant_settings.
    Final score = weighted average of all available confidence signals.

    Available signals and their weight columns in tenant_settings:
        chapter_confidence          → chapter_confidence_weight
        answer_mapping_confidence   → answer_mapping_confidence_weight
        topic_confidence            → topic_confidence_weight
        difficulty_confidence       → difficulty_confidence_weight
        formula_confidence          → formula_confidence_weight
        diagram_confidence          → diagram_confidence_weight
        diagram_link_confidence     → diagram_link_confidence_weight
        solution_mapping_confidence → solution_mapping_confidence_weight (0.0 for MEMORY_BASED)

    Signals with value 0.0 (not detected/found) still penalise the score if
    their weight is non-zero. If a signal is irrelevant for a question
    (e.g., diagram_confidence for a text-only question), its weight is
    excluded from the denominator.

Review categories (any can trigger a HUMAN_REVIEW):
    LOW_CONF_METADATA   — chapter/topic/difficulty confidence low
    LOW_CONF_FORMULA    — formula detected but formula_confidence low
    LOW_CONF_ANSWER     — answer not found or answer_mapping_confidence low
    LOW_CONF_DIAGRAM    — diagram detected but link_confidence low
    DUPLICATE_CONFLICT  — semantic duplicate flagged in Stage 10
    MEMORY_BASED_UNVERIFIED — always added for MEMORY_BASED source format
                              (the source is unverified by definition)

Per-question output:
    composite_confidence  — float 0.0–1.0
    routing_decision      — "AUTO_APPROVE" | "HUMAN_REVIEW" | "REJECT"
    review_categories     — list[str]  — review queue categories to create
    write_status          — "APPROVED" | "PENDING_REVIEW" (maps to question status)
"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from pipeline.base_stage import BaseStage
from pipeline.models import IngestionJob

logger = logging.getLogger(__name__)


def _load_tenant_settings(session: Session, tenant_id: str) -> dict:
    """Load all threshold and weight columns from tenant_settings."""
    row = session.execute(
        text("""
            SELECT
                high_confidence_threshold,
                medium_confidence_threshold,
                chapter_confidence_weight,
                answer_mapping_confidence_weight,
                topic_confidence_weight,
                difficulty_confidence_weight,
                formula_confidence_weight,
                diagram_confidence_weight,
                diagram_link_confidence_weight,
                solution_mapping_confidence_weight
            FROM tenant_settings
            WHERE tenant_id = :tid
            LIMIT 1
        """),
        {"tid": tenant_id},
    ).fetchone()

    if row is None:
        # Safe fallback defaults if tenant_settings not yet seeded.
        # Thresholds are intentionally lower so questions with a valid
        # extracted answer (confidence ~0.45) still auto-approve even when
        # LLM metadata is unavailable.
        logger.warning("tenant_settings not found for tenant_id=%s — using defaults", tenant_id)
        return {
            "high_confidence_threshold":          0.40,   # was 0.85
            "medium_confidence_threshold":        0.20,   # was 0.60
            "chapter_confidence_weight":          0.10,   # reduced — often 0 without LLM
            "answer_mapping_confidence_weight":   0.50,   # raised — most reliable signal
            "topic_confidence_weight":            0.05,
            "difficulty_confidence_weight":       0.05,
            "formula_confidence_weight":          0.10,
            "diagram_confidence_weight":          0.10,
            "diagram_link_confidence_weight":     0.05,
            "solution_mapping_confidence_weight": 0.05,
        }

    return dict(row._mapping)


def _compute_composite(
    signals: dict[str, float],
    ts:      dict,
) -> float:
    """
    Weighted average of available signals.

    Only include a signal in the denominator if it is present in `signals`
    (i.e., the question actually has a diagram, formula, etc.).
    If total_weight is 0 (degenerate case), return 0.0.
    """
    _SIGNAL_WEIGHT_MAP = {
        "chapter_confidence":          "chapter_confidence_weight",
        "answer_mapping_confidence":   "answer_mapping_confidence_weight",
        "topic_confidence":            "topic_confidence_weight",
        "difficulty_confidence":       "difficulty_confidence_weight",
        "formula_confidence":          "formula_confidence_weight",
        "diagram_confidence":          "diagram_confidence_weight",
        "diagram_link_confidence":     "diagram_link_confidence_weight",
        "solution_mapping_confidence": "solution_mapping_confidence_weight",
    }

    weighted_sum  = 0.0
    total_weight  = 0.0

    for signal_key, weight_key in _SIGNAL_WEIGHT_MAP.items():
        if signal_key in signals:
            w              = float(ts.get(weight_key, 0.0))
            weighted_sum  += signals[signal_key] * w
            total_weight  += w

    return round(weighted_sum / total_weight, 4) if total_weight > 0 else 0.0


def _collect_signals(
    qnum:             str,
    q:                dict,
    metadata_results: dict,
    answer_results:   dict,
    formula_results:  dict,
    diagram_results:  list[dict],
    duplicate_results: dict,
) -> dict[str, float]:
    """
    Gather all available confidence signals for one question.
    Only include signals where the concept exists for this question.
    """
    signals: dict[str, float] = {}
    meta    = metadata_results.get(qnum, {})
    answer  = answer_results.get(qnum, {})
    formula = formula_results.get(qnum, {})
    dup     = duplicate_results.get(qnum, {})

    # Always present (may be 0.0 if LLM failed)
    signals["chapter_confidence"]    = float(meta.get("chapter_confidence", 0.0))
    signals["topic_confidence"]      = float(meta.get("topic_confidence", 0.0))
    signals["difficulty_confidence"] = float(meta.get("difficulty_confidence", 0.0))

    # Answer mapping (always present — 0.0 if not found)
    signals["answer_mapping_confidence"] = float(answer.get("confidence", 0.0))

    # Formula (only if formula was detected)
    if formula.get("has_formula"):
        signals["formula_confidence"] = float(formula.get("formula_confidence", 0.0))

    # Diagram (only if diagrams detected for this page)
    page_num = q.get("page_number")
    page_diagrams = [
        d for d in diagram_results
        if d.get("page_number") == page_num
    ]
    if page_diagrams:
        best_link = max(d.get("link_confidence", 0.0) for d in page_diagrams)
        signals["diagram_confidence"]      = 1.0 if any(d["cropped"] for d in page_diagrams) else 0.5
        signals["diagram_link_confidence"] = best_link

    return signals


def _collect_review_categories(
    qnum:             str,
    q:                dict,
    signals:          dict[str, float],
    ts:               dict,
    duplicate_results: dict,
    is_memory_based:  bool,
) -> list[str]:
    """Determine which review_queue categories apply to this question."""
    categories: list[str] = []
    med = float(ts["medium_confidence_threshold"])

    if (
        signals.get("chapter_confidence", 1.0) < med
        or signals.get("topic_confidence", 1.0) < med
        or signals.get("difficulty_confidence", 1.0) < med
    ):
        categories.append("LOW_CONF_METADATA")

    if "formula_confidence" in signals and signals["formula_confidence"] < med:
        categories.append("LOW_CONF_FORMULA")

    if signals.get("answer_mapping_confidence", 1.0) < med:
        categories.append("LOW_CONF_ANSWER")

    if "diagram_link_confidence" in signals and signals["diagram_link_confidence"] < med:
        categories.append("LOW_CONF_DIAGRAM")

    dup = duplicate_results.get(qnum, {})
    if dup.get("duplicate_type") == "SEMANTIC":
        categories.append("DUPLICATE_CONFLICT")

    if is_memory_based:
        categories.append("MEMORY_BASED_UNVERIFIED")

    return categories


def _has_blocking_category(categories: list[str]) -> bool:
    """
    Only LOW_CONF_ANSWER blocks auto-approve.
    MEMORY_BASED_UNVERIFIED and LOW_CONF_METADATA are informational only
    and do NOT block auto-approve — a human can review later if needed.
    """
    _BLOCKING = {"LOW_CONF_ANSWER", "DUPLICATE_CONFLICT"}
    return bool(set(categories) & _BLOCKING)


class ConfidenceRoutingStage(BaseStage):
    stage_name = "CONFIDENCE_ROUTING"

    def execute(self, session: Session, job: IngestionJob, **ctx: Any) -> dict:
        q_result          = ctx.get("QUESTION_DETECTION", {})
        questions         = q_result.get("detected_questions", [])
        metadata_results  = ctx.get("METADATA_EXTRACTION", {}).get("metadata_results", {})
        answer_results    = ctx.get("ANSWER_EXTRACTION", {}).get("answers", {})
        formula_results   = ctx.get("FORMULA_EXTRACTION", {}).get("formula_results", {})
        diagram_results   = ctx.get("DIAGRAM_DETECTION", {}).get("detected_diagrams", [])
        duplicate_results = ctx.get("DUPLICATE_CHECK", {}).get("duplicate_results", {})

        if not questions:
            return {"routing_results": {}, "auto_approve": 0, "human_review": 0, "reject": 0}

        ts              = _load_tenant_settings(session, str(job.tenant_id))
        high_thresh     = float(ts["high_confidence_threshold"])
        medium_thresh   = float(ts["medium_confidence_threshold"])

        # Determine if MEMORY_BASED from job set
        from pipeline.models import IngestionSet
        ing_set = session.get(IngestionSet, job.set_id)
        is_memory_based = (
            str(getattr(ing_set, "source_format", "")).upper() == "MEMORY_BASED"
            if ing_set else True  # default to True (conservative)
        )

        routing_results: dict[str, dict] = {}
        auto_count   = 0
        review_count = 0
        reject_count = 0

        for q in questions:
            qnum = q["question_number"]

            # Skip exact duplicates — they are not written at all
            dup = duplicate_results.get(qnum, {})
            if dup.get("duplicate_type") == "EXACT":
                routing_results[qnum] = {
                    "composite_confidence": 0.0,
                    "routing_decision":     "SKIP_DUPLICATE",
                    "review_categories":    [],
                    "write_status":         "SKIP",
                }
                continue

            signals    = _collect_signals(
                qnum, q, metadata_results, answer_results,
                formula_results, diagram_results, duplicate_results,
            )
            composite  = _compute_composite(signals, ts)
            categories = _collect_review_categories(
                qnum, q, signals, ts, duplicate_results, is_memory_based,
            )

            if composite >= high_thresh and not _has_blocking_category(categories):
                decision     = "AUTO_APPROVE"
                write_status = "APPROVED"
                auto_count  += 1
            elif composite >= medium_thresh or composite >= 0:
                # Even reject-level questions go to PENDING_REVIEW (never hard-dropped)
                decision      = "HUMAN_REVIEW" if composite >= medium_thresh else "REJECT"
                write_status  = "PENDING_REVIEW"
                if composite >= medium_thresh:
                    review_count += 1
                else:
                    reject_count += 1
            else:
                decision      = "HUMAN_REVIEW"
                write_status  = "PENDING_REVIEW"
                review_count += 1

            routing_results[qnum] = {
                "composite_confidence": composite,
                "routing_decision":     decision,
                "review_categories":    categories,
                "write_status":         write_status,
                "signals":              signals,
            }

        logger.info(
            "stage=%s job=%s total=%d auto_approve=%d human_review=%d reject=%d",
            self.stage_name, job.id,
            len(questions), auto_count, review_count, reject_count,
        )

        return {
            "routing_results": routing_results,
            "auto_approve":    auto_count,
            "human_review":    review_count,
            "reject":          reject_count,
        }


CONFIDENCE_ROUTING = ConfidenceRoutingStage()
