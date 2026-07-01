"""
SQLAlchemy ORM models for pipeline writes.

These map to the existing DDL (revision 0001). The schema is never
modified here — do not add create_table=True or change column types.

Design rules:
  - create_type=False on all Enum types (already exist in PostgreSQL)
  - server_default mirrors DDL defaults exactly
  - nullable matches DDL NOT NULL constraints exactly
  - Relationships are NOT declared — pipeline uses explicit ID references
  - TenantSettings is declared read-only (no pipeline writes)
"""
from __future__ import annotations

import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Enum as SAEnum,
    Integer,
    Numeric,
    String,
    Text,
    TIMESTAMP,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import declarative_base

Base = declarative_base()


# ---------------------------------------------------------------------------
# Enum type declarations
# ---------------------------------------------------------------------------
# All create_type=False — these types exist from migration 0001.

_ingestion_job_status = SAEnum(
    "PENDING", "RUNNING", "COMPLETE", "FAILED", "REVIEW_QUEUE",
    name="ingestion_job_status_enum", create_type=False,
)
_ingestion_set_status = SAEnum(
    "PENDING", "IN_PROGRESS", "COMPLETE", "PARTIALLY_COMPLETE", "FAILED",
    name="ingestion_set_status_enum", create_type=False,
)
_ingestion_document_type = SAEnum(
    "QUESTION_PAPER", "ANSWER_KEY", "SOLUTIONS",
    name="ingestion_document_type_enum", create_type=False,
)
_ingestion_paper_type = SAEnum(
    "TEST", "DPP", "MODULE", "OFFICIAL_PAPER", "MEMORY_BASED",
    name="ingestion_paper_type_enum", create_type=False,
)
_ingestion_stage = SAEnum(
    "PRE_PROCESSING", "TEXT_EXTRACTION", "LAYOUT_ANALYSIS",
    "QUESTION_DETECTION", "ANSWER_EXTRACTION", "DIAGRAM_DETECTION",
    "FORMULA_EXTRACTION", "METADATA_EXTRACTION", "EMBEDDING_GENERATION",
    "DUPLICATE_CHECK", "CONFIDENCE_ROUTING", "WRITE_TO_POSTGRESQL",
    "WRITE_TO_QDRANT", "COMPLETE",
    name="ingestion_stage_enum", create_type=False,
)
_question_type = SAEnum(
    "SINGLE_CORRECT", "MULTIPLE_CORRECT", "INTEGER", "MATCHING", "ASSERTION_REASON",
    name="question_type_enum", create_type=False,
)
_question_status = SAEnum(
    "PENDING_REVIEW", "APPROVED", "REJECTED",
    name="question_status_enum", create_type=False,
)
_source_format = SAEnum(
    "MEMORY_BASED", "DIGITAL_LABELED", "DIGITAL_UNLABELED", "SCANNED",
    name="source_format_enum", create_type=False,
)
_source_type = SAEnum(
    "PYQ", "COACHING_MATERIAL", "DPP", "TEST_SERIES",
    "MEMORY_BASED", "MODULE", "AI_GENERATED_VARIATION",
    name="source_type_enum", create_type=False,
)
_exam_name = SAEnum(
    "JEE_MAIN", "JEE_ADVANCED", "NEET", "CUET", "COACHING_SPECIFIC",
    name="exam_name_enum", create_type=False,
)
_difficulty = SAEnum(
    "EASY", "MEDIUM", "HARD",
    name="difficulty_enum", create_type=False,
)
_diagram_type = SAEnum(
    "PHYSICS", "CIRCUIT", "LOGIC_GATE", "STRUCTURE_DIAGRAM", "OTHER",
    name="diagram_type_enum", create_type=False,
)
_review_category = SAEnum(
    "LOW_CONF_METADATA", "LOW_CONF_FORMULA", "LOW_CONF_ANSWER",
    "LOW_CONF_DIAGRAM", "DUPLICATE_CONFLICT",
    "MEMORY_BASED_UNVERIFIED", "AI_VARIATION_REVIEW",
    name="review_category_enum", create_type=False,
)
_review_status = SAEnum(
    "PENDING", "ASSIGNED", "RESOLVED", "ESCALATED",
    name="review_status_enum", create_type=False,
)


# ---------------------------------------------------------------------------
# Infrastructure models (read-only in pipeline)
# ---------------------------------------------------------------------------

class TenantSettings(Base):
    """
    Read-only in pipeline. Thresholds and weights are always loaded
    fresh from this table at the start of CONFIDENCE_ROUTING stage.
    """
    __tablename__ = "tenant_settings"

    id        = Column(PGUUID(as_uuid=True), primary_key=True)
    tenant_id = Column(PGUUID(as_uuid=True), nullable=False, unique=True)

    # Confidence thresholds
    high_confidence_threshold   = Column(Numeric(4, 3), nullable=False)
    medium_confidence_threshold = Column(Numeric(4, 3), nullable=False)
    page_quality_threshold      = Column(Numeric(4, 3), nullable=False)

    # Composite confidence weights
    chapter_confidence_weight            = Column(Numeric(4, 3), nullable=False)
    answer_mapping_confidence_weight     = Column(Numeric(4, 3), nullable=False)
    topic_confidence_weight              = Column(Numeric(4, 3), nullable=False)
    difficulty_confidence_weight         = Column(Numeric(4, 3), nullable=False)
    formula_confidence_weight            = Column(Numeric(4, 3), nullable=False)
    diagram_confidence_weight            = Column(Numeric(4, 3), nullable=False)
    diagram_link_confidence_weight       = Column(Numeric(4, 3), nullable=False)
    solution_mapping_confidence_weight   = Column(Numeric(4, 3), nullable=False)

    # Review SLA
    review_sla_hours = Column(Integer, nullable=False)


# ---------------------------------------------------------------------------
# Ingestion models
# ---------------------------------------------------------------------------

class IngestionSet(Base):
    __tablename__ = "ingestion_sets"

    id          = Column(PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id   = Column(PGUUID(as_uuid=True), nullable=False)
    set_name    = Column(Text, nullable=False)
    paper_type  = Column(_ingestion_paper_type, nullable=False)
    source_format = Column(_source_format, nullable=False)
    question_pdf_path   = Column(Text, nullable=False)
    answer_key_pdf_path = Column(Text, nullable=True)
    solutions_pdf_path  = Column(Text, nullable=True)
    source_hash = Column(Text, nullable=True)
    status      = Column(_ingestion_set_status, nullable=False, server_default=text("'PENDING'"))
    notes       = Column(Text, nullable=True)
    is_deleted  = Column(Boolean, nullable=False, server_default=text("FALSE"))
    created_by  = Column(PGUUID(as_uuid=True), nullable=False)
    created_at  = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())
    updated_at  = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())


class IngestionJob(Base):
    __tablename__ = "ingestion_jobs"

    id            = Column(PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    set_id        = Column(PGUUID(as_uuid=True), nullable=False)
    tenant_id     = Column(PGUUID(as_uuid=True), nullable=False)
    document_type = Column(_ingestion_document_type, nullable=False)
    file_path     = Column(Text, nullable=False)
    current_stage = Column(_ingestion_stage, nullable=True)
    status        = Column(_ingestion_job_status, nullable=False, server_default=text("'PENDING'"))
    retry_count   = Column(Integer, nullable=False, server_default=text("0"))

    # JSONB — pipeline reads/appends using text() SQL, not ORM
    completed_stages = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    stage_results    = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))

    questions_extracted = Column(Integer, nullable=False, server_default=text("0"))
    questions_ingested  = Column(Integer, nullable=False, server_default=text("0"))
    page_count          = Column(Integer, nullable=True)
    celery_task_id      = Column(Text, nullable=True)
    started_at          = Column(TIMESTAMP(timezone=True), nullable=True)
    completed_at        = Column(TIMESTAMP(timezone=True), nullable=True)
    total_duration_ms   = Column(BigInteger, nullable=True)
    created_at          = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())
    updated_at          = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())


class IngestionError(Base):
    __tablename__ = "ingestion_errors"

    id              = Column(PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    job_id          = Column(PGUUID(as_uuid=True), nullable=False)
    tenant_id       = Column(PGUUID(as_uuid=True), nullable=False)
    stage           = Column(_ingestion_stage, nullable=False)
    page_number     = Column(Integer, nullable=True)
    retry_attempt   = Column(Integer, nullable=False, server_default=text("0"))
    error_code      = Column(Text, nullable=False)
    error_message   = Column(Text, nullable=False)
    raw_context     = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    is_resolved     = Column(Boolean, nullable=False, server_default=text("FALSE"))
    resolved_by     = Column(PGUUID(as_uuid=True), nullable=True)
    resolved_at     = Column(TIMESTAMP(timezone=True), nullable=True)
    resolution_note = Column(Text, nullable=True)
    created_at      = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())


# ---------------------------------------------------------------------------
# Content models (pipeline creates these)
# ---------------------------------------------------------------------------

class Question(Base):
    __tablename__ = "questions"

    id                   = Column(PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id            = Column(PGUUID(as_uuid=True), nullable=False)
    parent_question_id   = Column(PGUUID(as_uuid=True), nullable=True)
    variation_number     = Column(Integer, nullable=True)
    sub_question_label   = Column(Text, nullable=True)
    question_number      = Column(Text, nullable=True)
    question_text        = Column(Text, nullable=False)
    question_text_latex  = Column(Text, nullable=True)
    options              = Column(JSONB, nullable=True)
    question_type        = Column(_question_type, nullable=False)
    subject              = Column(Text, nullable=False)
    has_diagram          = Column(Boolean, nullable=False, server_default=text("FALSE"))
    has_formula          = Column(Boolean, nullable=False, server_default=text("FALSE"))
    source_format        = Column(_source_format, nullable=False)
    language_code        = Column(String(2), nullable=False, server_default=text("'en'"))
    is_ai_generated      = Column(Boolean, nullable=False, server_default=text("FALSE"))
    is_deleted           = Column(Boolean, nullable=False, server_default=text("FALSE"))
    is_official_pyq      = Column(Boolean, nullable=False, server_default=text("FALSE"))
    status               = Column(_question_status, nullable=False, server_default=text("'PENDING_REVIEW'"))
    ingestion_job_id     = Column(PGUUID(as_uuid=True), nullable=True)
    page_number          = Column(Integer, nullable=True)
    content_hash         = Column(Text, nullable=True)   # SHA-256 of normalised question_text
    embedding_model_version = Column(Text, nullable=True)
    embedded_at          = Column(TIMESTAMP(timezone=True), nullable=True)
    current_version      = Column(Integer, nullable=False, server_default=text("1"))
    created_by           = Column(PGUUID(as_uuid=True), nullable=False)
    created_at           = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())
    updated_at           = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())


class QuestionMetadata(Base):
    __tablename__ = "question_metadata"

    id                          = Column(PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    question_id                 = Column(PGUUID(as_uuid=True), nullable=False, unique=True)
    tenant_id                   = Column(PGUUID(as_uuid=True), nullable=False)
    chapter                     = Column(Text, nullable=True)
    topic                       = Column(Text, nullable=True)
    difficulty                  = Column(_difficulty, nullable=True)
    syllabus_chapter_id         = Column(PGUUID(as_uuid=True), nullable=True)
    latex_blocks                = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    topic_confidence            = Column(Numeric(4, 3), nullable=False, server_default=text("0.000"))
    chapter_confidence          = Column(Numeric(4, 3), nullable=False, server_default=text("0.000"))
    difficulty_confidence       = Column(Numeric(4, 3), nullable=False, server_default=text("0.000"))
    formula_confidence          = Column(Numeric(4, 3), nullable=False, server_default=text("0.000"))
    diagram_confidence          = Column(Numeric(4, 3), nullable=False, server_default=text("0.000"))
    diagram_link_confidence     = Column(Numeric(4, 3), nullable=False, server_default=text("0.000"))
    answer_mapping_confidence   = Column(Numeric(4, 3), nullable=False, server_default=text("0.000"))
    solution_mapping_confidence = Column(Numeric(4, 3), nullable=False, server_default=text("0.000"))
    question_confidence         = Column(Numeric(4, 3), nullable=False, server_default=text("0.000"))
    source_page_quality_score   = Column(Numeric(4, 3), nullable=True)
    routing_decision            = Column(Text, nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())


class QuestionSource(Base):
    __tablename__ = "question_sources"

    id               = Column(PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    question_id      = Column(PGUUID(as_uuid=True), nullable=False, unique=True)
    tenant_id        = Column(PGUUID(as_uuid=True), nullable=False)
    source_type      = Column(_source_type, nullable=False)
    exam_name        = Column(_exam_name, nullable=False)
    exam_year        = Column(Integer, nullable=True)
    exam_paper       = Column(Text, nullable=True)
    source_institute = Column(Text, nullable=True)
    is_official_pyq  = Column(Boolean, nullable=False, server_default=text("FALSE"))
    is_memory_based  = Column(Boolean, nullable=False, server_default=text("FALSE"))
    is_superseded    = Column(Boolean, nullable=False, server_default=text("FALSE"))
    canonical_pyq_id = Column(PGUUID(as_uuid=True), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())


class AnswerKey(Base):
    __tablename__ = "answer_keys"

    id              = Column(PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    question_id     = Column(PGUUID(as_uuid=True), nullable=False, unique=True)
    tenant_id       = Column(PGUUID(as_uuid=True), nullable=False)
    correct_options = Column(JSONB, nullable=True)
    integer_answer  = Column(Numeric(10, 4), nullable=True)
    is_verified     = Column(Boolean, nullable=False, server_default=text("FALSE"))
    verified_by     = Column(PGUUID(as_uuid=True), nullable=True)
    verified_at     = Column(TIMESTAMP(timezone=True), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())


class Solution(Base):
    __tablename__ = "solutions"

    id                  = Column(PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    question_id         = Column(PGUUID(as_uuid=True), nullable=False, unique=True)
    tenant_id           = Column(PGUUID(as_uuid=True), nullable=False)
    solution_text       = Column(Text, nullable=False)
    solution_text_latex = Column(Text, nullable=True)
    steps               = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    source              = Column(Text, nullable=False, server_default=text("'EXTRACTED'"))
    created_at = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())


class Diagram(Base):
    __tablename__ = "diagrams"

    id              = Column(PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    question_id     = Column(PGUUID(as_uuid=True), nullable=False)
    tenant_id       = Column(PGUUID(as_uuid=True), nullable=False)
    storage_path    = Column(Text, nullable=False)
    diagram_type    = Column(_diagram_type, nullable=False, server_default=text("'OTHER'"))
    page_number     = Column(Integer, nullable=True)
    bounding_box    = Column(JSONB, nullable=True)
    file_size_bytes = Column(Integer, nullable=True)
    width_px        = Column(Integer, nullable=True)
    height_px       = Column(Integer, nullable=True)
    link_confidence = Column(Numeric(4, 3), nullable=False, server_default=text("0.000"))
    is_deleted      = Column(Boolean, nullable=False, server_default=text("FALSE"))
    created_at      = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())


class ReviewQueue(Base):
    __tablename__ = "review_queue"

    id               = Column(PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id        = Column(PGUUID(as_uuid=True), nullable=False)
    question_id      = Column(PGUUID(as_uuid=True), nullable=False)
    ingestion_job_id = Column(PGUUID(as_uuid=True), nullable=True)
    category         = Column(_review_category, nullable=False)
    status           = Column(_review_status, nullable=False, server_default=text("'PENDING'"))
    assigned_to      = Column(PGUUID(as_uuid=True), nullable=True)
    assigned_at      = Column(TIMESTAMP(timezone=True), nullable=True)
    due_at           = Column(TIMESTAMP(timezone=True), nullable=True)
    sla_breached     = Column(Boolean, nullable=False, server_default=text("FALSE"))
    resolved_at      = Column(TIMESTAMP(timezone=True), nullable=True)
    resolution       = Column(Text, nullable=True)
    escalated_to     = Column(PGUUID(as_uuid=True), nullable=True)
    escalated_at     = Column(TIMESTAMP(timezone=True), nullable=True)
    escalation_note  = Column(Text, nullable=True)
    reviewer_notes   = Column(Text, nullable=True)
    created_at       = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())
    updated_at       = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())
