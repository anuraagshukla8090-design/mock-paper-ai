"""Initial schema.

Creates all 28 tables, 18 enum types, all indexes, all RLS policies,
trigger functions, application roles, and seed data.

Revision ID:  0001
Revises:      —
Created:      2026-06-25
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision      = "0001"
down_revision = None
branch_labels = None
depends_on    = None


def _e(sql: str) -> None:
    """Execute raw SQL. Single point of change if execution semantics change."""
    op.execute(sa.text(sql))


# ===========================================================================
# UPGRADE
# ===========================================================================

def upgrade() -> None:
    _setup_extensions()
    _create_enum_types()
    _create_application_roles()
    _create_helper_functions()
    _create_infrastructure_tables()
    _create_content_tables()
    _create_marking_tables()
    _create_syllabus_tables()
    _create_canonical_registry()
    _create_paper_tables()
    _create_ingestion_tables()
    _create_review_tracking_tables()
    _apply_deferred_foreign_keys()
    _create_indexes()
    _enable_rls()
    _create_rls_policies()
    _seed_data()


# ---------------------------------------------------------------------------
# 1. Extensions
# ---------------------------------------------------------------------------

def _setup_extensions() -> None:
    _e("CREATE EXTENSION IF NOT EXISTS pgcrypto")


# ---------------------------------------------------------------------------
# 2. Enum types
# ---------------------------------------------------------------------------

def _create_enum_types() -> None:
    _e("""
        CREATE TYPE role_name AS ENUM (
            'SUPER_ADMIN', 'COACHING_ADMIN', 'TEACHER', 'REVIEWER'
        )
    """)
    _e("""
        CREATE TYPE question_type_enum AS ENUM (
            'SINGLE_CORRECT', 'MULTIPLE_CORRECT', 'INTEGER',
            'MATCHING', 'ASSERTION_REASON'
        )
    """)
    _e("""
        CREATE TYPE source_format_enum AS ENUM (
            'MEMORY_BASED', 'DIGITAL_LABELED', 'DIGITAL_UNLABELED', 'SCANNED'
        )
    """)
    _e("""
        CREATE TYPE question_status_enum AS ENUM (
            'PENDING_REVIEW', 'APPROVED', 'REJECTED'
        )
    """)
    _e("""
        CREATE TYPE difficulty_enum AS ENUM (
            'EASY', 'MEDIUM', 'HARD'
        )
    """)
    _e("""
        CREATE TYPE source_type_enum AS ENUM (
            'PYQ', 'COACHING_MATERIAL', 'DPP', 'TEST_SERIES',
            'MEMORY_BASED', 'MODULE', 'AI_GENERATED_VARIATION'
        )
    """)
    _e("""
        CREATE TYPE exam_name_enum AS ENUM (
            'JEE_MAIN', 'JEE_ADVANCED', 'NEET', 'CUET', 'COACHING_SPECIFIC'
        )
    """)
    _e("""
        CREATE TYPE diagram_type_enum AS ENUM (
            'PHYSICS', 'CIRCUIT', 'LOGIC_GATE', 'STRUCTURE_DIAGRAM', 'OTHER'
        )
    """)
    _e("""
        CREATE TYPE ingestion_paper_type_enum AS ENUM (
            'TEST', 'DPP', 'MODULE', 'OFFICIAL_PAPER', 'MEMORY_BASED'
        )
    """)
    _e("""
        CREATE TYPE ingestion_document_type_enum AS ENUM (
            'QUESTION_PAPER', 'ANSWER_KEY', 'SOLUTIONS'
        )
    """)
    _e("""
        CREATE TYPE ingestion_stage_enum AS ENUM (
            'PRE_PROCESSING', 'TEXT_EXTRACTION', 'LAYOUT_ANALYSIS',
            'QUESTION_DETECTION', 'ANSWER_EXTRACTION', 'DIAGRAM_DETECTION',
            'FORMULA_EXTRACTION', 'METADATA_EXTRACTION', 'EMBEDDING_GENERATION',
            'DUPLICATE_CHECK', 'CONFIDENCE_ROUTING', 'WRITE_TO_POSTGRESQL',
            'WRITE_TO_QDRANT', 'COMPLETE'
        )
    """)
    _e("""
        CREATE TYPE ingestion_job_status_enum AS ENUM (
            'PENDING', 'RUNNING', 'COMPLETE', 'FAILED', 'REVIEW_QUEUE'
        )
    """)
    _e("""
        CREATE TYPE ingestion_set_status_enum AS ENUM (
            'PENDING', 'IN_PROGRESS', 'COMPLETE', 'PARTIALLY_COMPLETE', 'FAILED'
        )
    """)
    _e("""
        CREATE TYPE paper_status_enum AS ENUM (
            'DRAFT', 'APPROVED', 'ARCHIVED'
        )
    """)
    _e("""
        CREATE TYPE review_category_enum AS ENUM (
            'LOW_CONF_METADATA', 'LOW_CONF_FORMULA', 'LOW_CONF_ANSWER',
            'LOW_CONF_DIAGRAM', 'DUPLICATE_CONFLICT',
            'MEMORY_BASED_UNVERIFIED', 'AI_VARIATION_REVIEW'
        )
    """)
    _e("""
        CREATE TYPE review_status_enum AS ENUM (
            'PENDING', 'ASSIGNED', 'RESOLVED', 'ESCALATED'
        )
    """)
    _e("""
        CREATE TYPE flag_type_enum AS ENUM (
            'INCORRECT_ANSWER', 'UNCLEAR_QUESTION', 'WRONG_DIFFICULTY',
            'DIAGRAM_MISSING', 'FORMULA_RENDERING_ERROR',
            'FORMATTING_ISSUE', 'OTHER'
        )
    """)
    _e("""
        CREATE TYPE flag_status_enum AS ENUM (
            'OPEN', 'ACKNOWLEDGED', 'RESOLVED'
        )
    """)


# ---------------------------------------------------------------------------
# 3. Application roles
# ---------------------------------------------------------------------------

def _create_application_roles() -> None:
    _e("""
        DO $$ BEGIN
            CREATE ROLE app_user NOLOGIN;
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$
    """)
    _e("""
        DO $$ BEGIN
            CREATE ROLE migration_user NOLOGIN BYPASSRLS;
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$
    """)
    _e("GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO app_user")
    _e("GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO app_user")
    _e("REVOKE DELETE ON ALL TABLES IN SCHEMA public FROM app_user")
    _e("GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO migration_user")
    _e("GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO migration_user")


# ---------------------------------------------------------------------------
# 4. Helper functions
# ---------------------------------------------------------------------------

def _create_helper_functions() -> None:
    _e("""
        CREATE OR REPLACE FUNCTION set_updated_at()
        RETURNS TRIGGER AS $$
        BEGIN
            NEW.updated_at = NOW();
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)

    _e("""
        CREATE OR REPLACE FUNCTION enforce_user_tenant_required()
        RETURNS TRIGGER AS $$
        BEGIN
            IF NEW.tenant_id IS NULL THEN
                IF NOT EXISTS (
                    SELECT 1 FROM roles
                    WHERE  id   = NEW.role_id
                    AND    name = 'SUPER_ADMIN'
                ) THEN
                    RAISE EXCEPTION
                        'tenant_id is required for non-SUPER_ADMIN users. '
                        'role_id: %. Assign a tenant or use SUPER_ADMIN role.',
                        NEW.role_id
                    USING ERRCODE = 'check_violation';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)

    _e("""
        CREATE OR REPLACE FUNCTION current_tenant_id()
        RETURNS UUID AS $$
        DECLARE
            raw TEXT := current_setting('app.current_tenant_id', true);
        BEGIN
            IF raw IS NULL OR raw = '' THEN
                RETURN NULL;
            END IF;
            RETURN raw::UUID;
        EXCEPTION
            WHEN invalid_text_representation THEN
                RETURN NULL;
        END;
        $$ LANGUAGE plpgsql STABLE SECURITY DEFINER
    """)

    _e("""
        CREATE OR REPLACE FUNCTION is_super_admin()
        RETURNS BOOLEAN AS $$
        BEGIN
            RETURN COALESCE(
                current_setting('app.current_role', true), ''
            ) = 'SUPER_ADMIN';
        END;
        $$ LANGUAGE plpgsql STABLE SECURITY DEFINER
    """)

    _e("""
        CREATE OR REPLACE FUNCTION set_app_context(
            p_tenant_id UUID,
            p_user_id   UUID,
            p_role      TEXT
        )
        RETURNS VOID AS $$
        BEGIN
            PERFORM set_config(
                'app.current_tenant_id',
                COALESCE(p_tenant_id::TEXT, ''), true
            );
            PERFORM set_config(
                'app.current_user_id',
                COALESCE(p_user_id::TEXT, ''), true
            );
            PERFORM set_config(
                'app.current_role',
                COALESCE(p_role, ''), true
            );
        END;
        $$ LANGUAGE plpgsql SECURITY DEFINER
    """)


# ---------------------------------------------------------------------------
# 5. Infrastructure tables
# ---------------------------------------------------------------------------

def _create_infrastructure_tables() -> None:
    _e("""
        CREATE TABLE tenants (
            id         UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            name       TEXT        NOT NULL,
            slug       TEXT        NOT NULL,
            is_active  BOOLEAN     NOT NULL DEFAULT TRUE,
            is_deleted BOOLEAN     NOT NULL DEFAULT FALSE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_tenants_slug UNIQUE (slug),
            CONSTRAINT chk_tenants_slug_format
                CHECK (slug ~ '^[a-z0-9][a-z0-9\\-]{1,62}[a-z0-9]$')
        )
    """)
    _e("""
        CREATE TRIGGER trg_tenants_updated_at
            BEFORE UPDATE ON tenants
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)

    _e("""
        CREATE TABLE roles (
            id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            name        role_name   NOT NULL,
            description TEXT,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_roles_name UNIQUE (name)
        )
    """)

    _e("""
        CREATE TABLE permissions (
            id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            name        TEXT        NOT NULL,
            description TEXT,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_permissions_name UNIQUE (name),
            CONSTRAINT chk_permissions_name_format
                CHECK (name ~ '^[a-z_]+:[a-z_]+$')
        )
    """)

    _e("""
        CREATE TABLE role_permissions (
            role_id       UUID        NOT NULL REFERENCES roles(id)       ON DELETE CASCADE,
            permission_id UUID        NOT NULL REFERENCES permissions(id)  ON DELETE CASCADE,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (role_id, permission_id)
        )
    """)

    _e("""
        CREATE TABLE users (
            id            UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id     UUID        REFERENCES tenants(id) ON DELETE RESTRICT,
            role_id       UUID        NOT NULL REFERENCES roles(id) ON DELETE RESTRICT,
            email         TEXT        NOT NULL,
            password_hash TEXT        NOT NULL,
            full_name     TEXT        NOT NULL,
            is_active     BOOLEAN     NOT NULL DEFAULT TRUE,
            is_deleted    BOOLEAN     NOT NULL DEFAULT FALSE,
            last_login_at TIMESTAMPTZ,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    _e("""
        CREATE UNIQUE INDEX uq_users_tenant_email
            ON users (tenant_id, email)
            WHERE tenant_id IS NOT NULL AND is_deleted = FALSE
    """)
    _e("""
        CREATE UNIQUE INDEX uq_users_superadmin_email
            ON users (email)
            WHERE tenant_id IS NULL AND is_deleted = FALSE
    """)
    _e("""
        CREATE TRIGGER trg_users_tenant_required
            BEFORE INSERT OR UPDATE OF tenant_id, role_id ON users
            FOR EACH ROW EXECUTE FUNCTION enforce_user_tenant_required()
    """)
    _e("""
        CREATE TRIGGER trg_users_updated_at
            BEFORE UPDATE ON users
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)

    _e("""
        CREATE TABLE tenant_settings (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL UNIQUE
                                 REFERENCES tenants(id) ON DELETE RESTRICT,
            high_confidence_threshold            NUMERIC(4,3) NOT NULL DEFAULT 0.850,
            medium_confidence_threshold          NUMERIC(4,3) NOT NULL DEFAULT 0.600,
            chapter_confidence_weight            NUMERIC(4,3) NOT NULL DEFAULT 0.350,
            answer_mapping_confidence_weight     NUMERIC(4,3) NOT NULL DEFAULT 0.300,
            topic_confidence_weight              NUMERIC(4,3) NOT NULL DEFAULT 0.150,
            difficulty_confidence_weight         NUMERIC(4,3) NOT NULL DEFAULT 0.100,
            formula_confidence_weight            NUMERIC(4,3) NOT NULL DEFAULT 0.100,
            diagram_confidence_weight            NUMERIC(4,3) NOT NULL DEFAULT 0.100,
            diagram_link_confidence_weight       NUMERIC(4,3) NOT NULL DEFAULT 0.100,
            solution_mapping_confidence_weight   NUMERIC(4,3) NOT NULL DEFAULT 0.080,
            page_quality_threshold               NUMERIC(4,3) NOT NULL DEFAULT 0.700,
            max_diagram_questions_percent        NUMERIC(4,3) NOT NULL DEFAULT 0.400,
            max_chapter_balance_percent          NUMERIC(4,3) NOT NULL DEFAULT 0.300,
            review_sla_hours                     INTEGER      NOT NULL DEFAULT 48,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT chk_ts_high_range
                CHECK (high_confidence_threshold BETWEEN 0.001 AND 1.000),
            CONSTRAINT chk_ts_medium_range
                CHECK (medium_confidence_threshold BETWEEN 0.001 AND 1.000),
            CONSTRAINT chk_ts_threshold_ordering
                CHECK (high_confidence_threshold > medium_confidence_threshold),
            CONSTRAINT chk_ts_page_quality_range
                CHECK (page_quality_threshold BETWEEN 0.001 AND 1.000),
            CONSTRAINT chk_ts_diagram_pct_range
                CHECK (max_diagram_questions_percent BETWEEN 0.001 AND 1.000),
            CONSTRAINT chk_ts_chapter_balance_range
                CHECK (max_chapter_balance_percent BETWEEN 0.001 AND 1.000),
            CONSTRAINT chk_ts_sla_positive
                CHECK (review_sla_hours > 0),
            CONSTRAINT chk_ts_weights_positive
                CHECK (
                    chapter_confidence_weight            > 0 AND
                    answer_mapping_confidence_weight     > 0 AND
                    topic_confidence_weight              > 0 AND
                    difficulty_confidence_weight         > 0 AND
                    formula_confidence_weight            > 0 AND
                    diagram_confidence_weight            > 0 AND
                    diagram_link_confidence_weight       > 0 AND
                    solution_mapping_confidence_weight   > 0
                )
        )
    """)
    _e("""
        CREATE TRIGGER trg_tenant_settings_updated_at
            BEFORE UPDATE ON tenant_settings
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)


# ---------------------------------------------------------------------------
# 6. Content tables
# ---------------------------------------------------------------------------

def _create_content_tables() -> None:
    _e("""
        CREATE TABLE questions (
            id                      UUID                  PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id               UUID                  NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            parent_question_id      UUID                  REFERENCES questions(id) ON DELETE RESTRICT,
            variation_number        INTEGER,
            sub_question_label      TEXT,
            question_number         TEXT,
            question_text           TEXT                  NOT NULL,
            question_text_latex     TEXT,
            options                 JSONB,
            question_type           question_type_enum    NOT NULL,
            subject                 TEXT                  NOT NULL,
            has_diagram             BOOLEAN               NOT NULL DEFAULT FALSE,
            has_formula             BOOLEAN               NOT NULL DEFAULT FALSE,
            source_format           source_format_enum    NOT NULL,
            language_code           TEXT                  NOT NULL DEFAULT 'en',
            is_ai_generated         BOOLEAN               NOT NULL DEFAULT FALSE,
            is_deleted              BOOLEAN               NOT NULL DEFAULT FALSE,
            is_official_pyq         BOOLEAN               NOT NULL DEFAULT FALSE,
            status                  question_status_enum  NOT NULL DEFAULT 'PENDING_REVIEW',
            ingestion_job_id        UUID,
            page_number             INTEGER,
            embedding_model_version TEXT,
            embedded_at             TIMESTAMPTZ,
            current_version         INTEGER               NOT NULL DEFAULT 1,
            created_by              UUID                  NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
            created_at              TIMESTAMPTZ           NOT NULL DEFAULT NOW(),
            updated_at              TIMESTAMPTZ           NOT NULL DEFAULT NOW(),
            CONSTRAINT chk_q_variation_requires_parent
                CHECK (variation_number IS NULL OR parent_question_id IS NOT NULL),
            CONSTRAINT chk_q_sub_label_requires_parent
                CHECK (sub_question_label IS NULL OR parent_question_id IS NOT NULL),
            CONSTRAINT chk_q_ai_not_official_pyq
                CHECK (NOT (is_ai_generated = TRUE AND is_official_pyq = TRUE)),
            CONSTRAINT chk_q_version_positive
                CHECK (current_version >= 1),
            CONSTRAINT chk_q_language_code
                CHECK (language_code ~ '^[a-z]{2}$'),
            CONSTRAINT chk_q_integer_no_options
                CHECK (NOT (question_type = 'INTEGER' AND options IS NOT NULL)),
            CONSTRAINT chk_q_page_number_positive
                CHECK (page_number IS NULL OR page_number > 0)
        )
    """)
    _e("""
        CREATE TRIGGER trg_questions_updated_at
            BEFORE UPDATE ON questions
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)

    _e("""
        CREATE TABLE question_versions (
            id              UUID                  PRIMARY KEY DEFAULT gen_random_uuid(),
            question_id     UUID                  NOT NULL REFERENCES questions(id) ON DELETE RESTRICT,
            tenant_id       UUID                  NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            version_number  INTEGER               NOT NULL,
            question_text   TEXT                  NOT NULL,
            question_text_latex TEXT,
            options         JSONB,
            status          question_status_enum  NOT NULL,
            full_snapshot   JSONB                 NOT NULL,
            change_reason   TEXT,
            changed_by      UUID                  NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
            changed_at      TIMESTAMPTZ           NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_qv_question_version UNIQUE (question_id, version_number),
            CONSTRAINT chk_qv_version_positive CHECK (version_number >= 1)
        )
    """)

    _e("""
        CREATE TABLE question_metadata (
            id                          UUID            PRIMARY KEY DEFAULT gen_random_uuid(),
            question_id                 UUID            NOT NULL UNIQUE REFERENCES questions(id) ON DELETE RESTRICT,
            tenant_id                   UUID            NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            chapter                     TEXT,
            topic                       TEXT,
            difficulty                  difficulty_enum,
            syllabus_chapter_id         UUID,
            latex_blocks                JSONB           NOT NULL DEFAULT '[]'::JSONB,
            topic_confidence            NUMERIC(4,3)    NOT NULL DEFAULT 0.000,
            chapter_confidence          NUMERIC(4,3)    NOT NULL DEFAULT 0.000,
            difficulty_confidence       NUMERIC(4,3)    NOT NULL DEFAULT 0.000,
            formula_confidence          NUMERIC(4,3)    NOT NULL DEFAULT 0.000,
            diagram_confidence          NUMERIC(4,3)    NOT NULL DEFAULT 0.000,
            diagram_link_confidence     NUMERIC(4,3)    NOT NULL DEFAULT 0.000,
            answer_mapping_confidence   NUMERIC(4,3)    NOT NULL DEFAULT 0.000,
            solution_mapping_confidence NUMERIC(4,3)    NOT NULL DEFAULT 0.000,
            question_confidence         NUMERIC(4,3)    NOT NULL DEFAULT 0.000,
            source_page_quality_score   NUMERIC(4,3),
            routing_decision            TEXT,
            created_at  TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
            updated_at  TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
            CONSTRAINT chk_qm_confidence_ranges CHECK (
                topic_confidence            BETWEEN 0 AND 1 AND
                chapter_confidence          BETWEEN 0 AND 1 AND
                difficulty_confidence       BETWEEN 0 AND 1 AND
                formula_confidence          BETWEEN 0 AND 1 AND
                diagram_confidence          BETWEEN 0 AND 1 AND
                diagram_link_confidence     BETWEEN 0 AND 1 AND
                answer_mapping_confidence   BETWEEN 0 AND 1 AND
                solution_mapping_confidence BETWEEN 0 AND 1 AND
                question_confidence         BETWEEN 0 AND 1
            ),
            CONSTRAINT chk_qm_routing_decision_valid CHECK (
                routing_decision IS NULL OR
                routing_decision IN ('AUTO_INGESTED', 'REVIEW_QUEUE', 'MANDATORY_REVIEW')
            )
        )
    """)
    _e("""
        CREATE TRIGGER trg_question_metadata_updated_at
            BEFORE UPDATE ON question_metadata
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)

    _e("""
        CREATE TABLE question_sources (
            id               UUID              PRIMARY KEY DEFAULT gen_random_uuid(),
            question_id      UUID              NOT NULL UNIQUE REFERENCES questions(id) ON DELETE RESTRICT,
            tenant_id        UUID              NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            source_type      source_type_enum  NOT NULL,
            exam_name        exam_name_enum    NOT NULL,
            exam_year        INTEGER,
            exam_paper       TEXT,
            source_institute TEXT,
            is_official_pyq  BOOLEAN           NOT NULL DEFAULT FALSE,
            is_memory_based  BOOLEAN           NOT NULL DEFAULT FALSE,
            is_superseded    BOOLEAN           NOT NULL DEFAULT FALSE,
            canonical_pyq_id UUID,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT chk_qs_memory_not_official
                CHECK (NOT (is_memory_based = TRUE AND is_official_pyq = TRUE)),
            CONSTRAINT chk_qs_ai_variation_not_pyq
                CHECK (NOT (source_type = 'AI_GENERATED_VARIATION' AND is_official_pyq = TRUE)),
            CONSTRAINT chk_qs_canonical_requires_pyq_type
                CHECK (canonical_pyq_id IS NULL OR source_type = 'PYQ'),
            CONSTRAINT chk_qs_superseded_requires_memory_based
                CHECK (NOT (is_superseded = TRUE AND is_memory_based = FALSE)),
            CONSTRAINT chk_qs_exam_year_range
                CHECK (exam_year IS NULL OR exam_year BETWEEN 1990 AND 2100)
        )
    """)
    _e("""
        CREATE TRIGGER trg_question_sources_updated_at
            BEFORE UPDATE ON question_sources
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)

    _e("""
        CREATE TABLE answer_keys (
            id              UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            question_id     UUID        NOT NULL UNIQUE REFERENCES questions(id) ON DELETE RESTRICT,
            tenant_id       UUID        NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            correct_options JSONB,
            integer_answer  NUMERIC(10, 4),
            is_verified     BOOLEAN     NOT NULL DEFAULT FALSE,
            verified_by     UUID        REFERENCES users(id) ON DELETE SET NULL,
            verified_at     TIMESTAMPTZ,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT chk_ak_exactly_one_answer CHECK (
                (correct_options IS NOT NULL AND integer_answer IS NULL) OR
                (correct_options IS NULL     AND integer_answer IS NOT NULL)
            ),
            CONSTRAINT chk_ak_verified_requires_verifier
                CHECK (NOT (is_verified = TRUE AND verified_by IS NULL)),
            CONSTRAINT chk_ak_verified_at_consistency CHECK (
                (is_verified = TRUE  AND verified_at IS NOT NULL) OR
                (is_verified = FALSE AND verified_at IS NULL)
            )
        )
    """)
    _e("""
        CREATE TRIGGER trg_answer_keys_updated_at
            BEFORE UPDATE ON answer_keys
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)

    _e("""
        CREATE TABLE solutions (
            id                  UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            question_id         UUID        NOT NULL UNIQUE REFERENCES questions(id) ON DELETE RESTRICT,
            tenant_id           UUID        NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            solution_text       TEXT        NOT NULL,
            solution_text_latex TEXT,
            steps               JSONB       NOT NULL DEFAULT '[]'::JSONB,
            source              TEXT        NOT NULL DEFAULT 'EXTRACTED',
            created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT chk_sol_source_valid
                CHECK (source IN ('EXTRACTED', 'MANUAL'))
        )
    """)
    _e("""
        CREATE TRIGGER trg_solutions_updated_at
            BEFORE UPDATE ON solutions
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)

    _e("""
        CREATE TABLE diagrams (
            id              UUID                PRIMARY KEY DEFAULT gen_random_uuid(),
            question_id     UUID                NOT NULL REFERENCES questions(id) ON DELETE RESTRICT,
            tenant_id       UUID                NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            storage_path    TEXT                NOT NULL,
            diagram_type    diagram_type_enum   NOT NULL DEFAULT 'OTHER',
            page_number     INTEGER,
            bounding_box    JSONB,
            file_size_bytes INTEGER,
            width_px        INTEGER,
            height_px       INTEGER,
            link_confidence NUMERIC(4,3)        NOT NULL DEFAULT 0.000,
            is_deleted      BOOLEAN             NOT NULL DEFAULT FALSE,
            created_at      TIMESTAMPTZ         NOT NULL DEFAULT NOW(),
            CONSTRAINT chk_diag_link_confidence_range
                CHECK (link_confidence BETWEEN 0 AND 1),
            CONSTRAINT chk_diag_page_positive
                CHECK (page_number IS NULL OR page_number > 0),
            CONSTRAINT chk_diag_dimensions_positive CHECK (
                (width_px  IS NULL OR width_px  > 0) AND
                (height_px IS NULL OR height_px > 0)
            ),
            CONSTRAINT chk_diag_storage_path_format
                CHECK (storage_path ~ '^diagrams/[0-9a-f-]+/[0-9a-f-]+/[0-9a-f-]+\\.png$')
        )
    """)


# ---------------------------------------------------------------------------
# 7. Marking tables
# ---------------------------------------------------------------------------

def _create_marking_tables() -> None:
    _e("""
        CREATE TABLE question_types (
            id             UUID                PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id      UUID                NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            name           TEXT                NOT NULL,
            question_type  question_type_enum  NOT NULL,
            positive_marks NUMERIC(5, 2)       NOT NULL,
            negative_marks NUMERIC(5, 2)       NOT NULL DEFAULT 0.00,
            partial_rules  JSONB,
            description    TEXT,
            is_deleted     BOOLEAN             NOT NULL DEFAULT FALSE,
            created_at     TIMESTAMPTZ         NOT NULL DEFAULT NOW(),
            updated_at     TIMESTAMPTZ         NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_qt_tenant_name UNIQUE (tenant_id, name),
            CONSTRAINT chk_qt_positive_marks CHECK (positive_marks > 0),
            CONSTRAINT chk_qt_negative_marks CHECK (negative_marks <= 0),
            CONSTRAINT chk_qt_partial_rules_matching_only
                CHECK (partial_rules IS NULL OR question_type = 'MATCHING')
        )
    """)
    _e("""
        CREATE TRIGGER trg_question_types_updated_at
            BEFORE UPDATE ON question_types
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)

    _e("""
        CREATE TABLE marking_schemes (
            id               UUID              PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id        UUID              NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            name             TEXT              NOT NULL,
            exam_name        exam_name_enum    NOT NULL,
            exam_year        INTEGER,
            question_type_id UUID              NOT NULL REFERENCES question_types(id) ON DELETE RESTRICT,
            positive_marks   NUMERIC(5, 2)     NOT NULL,
            negative_marks   NUMERIC(5, 2)     NOT NULL DEFAULT 0.00,
            partial_rules    JSONB,
            is_deleted       BOOLEAN           NOT NULL DEFAULT FALSE,
            created_at       TIMESTAMPTZ       NOT NULL DEFAULT NOW(),
            updated_at       TIMESTAMPTZ       NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_ms_tenant_name UNIQUE (tenant_id, name),
            CONSTRAINT uq_ms_tenant_exam_year_type
                UNIQUE (tenant_id, exam_name, exam_year, question_type_id),
            CONSTRAINT chk_ms_positive_marks CHECK (positive_marks > 0),
            CONSTRAINT chk_ms_negative_marks CHECK (negative_marks <= 0),
            CONSTRAINT chk_ms_exam_year_range
                CHECK (exam_year IS NULL OR exam_year BETWEEN 1990 AND 2100)
        )
    """)
    _e("""
        CREATE TRIGGER trg_marking_schemes_updated_at
            BEFORE UPDATE ON marking_schemes
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)


# ---------------------------------------------------------------------------
# 8. Syllabus tables
# ---------------------------------------------------------------------------

def _create_syllabus_tables() -> None:
    _e("""
        CREATE TABLE syllabus_versions (
            id             UUID            PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id      UUID            NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            exam_name      exam_name_enum  NOT NULL,
            subject        TEXT            NOT NULL,
            version_name   TEXT            NOT NULL,
            effective_from DATE            NOT NULL,
            effective_to   DATE,
            is_current     BOOLEAN         NOT NULL DEFAULT FALSE,
            change_notes   TEXT,
            is_deleted     BOOLEAN         NOT NULL DEFAULT FALSE,
            created_by     UUID            NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
            created_at     TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
            updated_at     TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_sv_tenant_exam_subject_name
                UNIQUE (tenant_id, exam_name, subject, version_name),
            CONSTRAINT chk_sv_date_range
                CHECK (effective_to IS NULL OR effective_to > effective_from)
        )
    """)
    _e("""
        CREATE UNIQUE INDEX uq_sv_one_current_per_scope
            ON syllabus_versions (tenant_id, exam_name, subject)
            WHERE is_current = TRUE AND is_deleted = FALSE
    """)
    _e("""
        CREATE TRIGGER trg_syllabus_versions_updated_at
            BEFORE UPDATE ON syllabus_versions
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)

    _e("""
        CREATE TABLE syllabus_chapters (
            id                  UUID            PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id           UUID            NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            syllabus_version_id UUID            NOT NULL REFERENCES syllabus_versions(id) ON DELETE RESTRICT,
            exam_name           exam_name_enum  NOT NULL,
            subject             TEXT            NOT NULL,
            chapter_name        TEXT            NOT NULL,
            sequence_order      INTEGER         NOT NULL,
            chapter_code        TEXT,
            topics              JSONB           NOT NULL DEFAULT '[]'::JSONB,
            is_deleted          BOOLEAN         NOT NULL DEFAULT FALSE,
            created_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
            updated_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_sc_version_subject_order
                UNIQUE (syllabus_version_id, subject, sequence_order),
            CONSTRAINT uq_sc_version_subject_name
                UNIQUE (syllabus_version_id, subject, chapter_name),
            CONSTRAINT chk_sc_sequence_order_positive
                CHECK (sequence_order > 0),
            CONSTRAINT chk_sc_subject_not_empty
                CHECK (LENGTH(TRIM(subject)) > 0),
            CONSTRAINT chk_sc_chapter_name_not_empty
                CHECK (LENGTH(TRIM(chapter_name)) > 0)
        )
    """)
    _e("""
        CREATE TRIGGER trg_syllabus_chapters_updated_at
            BEFORE UPDATE ON syllabus_chapters
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)


# ---------------------------------------------------------------------------
# 9. Canonical PYQ registry
# ---------------------------------------------------------------------------

def _create_canonical_registry() -> None:
    _e("""
        CREATE TABLE canonical_pyqs (
            id                  UUID            PRIMARY KEY DEFAULT gen_random_uuid(),
            exam_name           exam_name_enum  NOT NULL,
            exam_year           INTEGER         NOT NULL,
            exam_paper          TEXT            NOT NULL,
            question_number     TEXT            NOT NULL,
            question_text       TEXT            NOT NULL,
            question_text_latex TEXT,
            question_text_hash  TEXT            NOT NULL,
            subject             TEXT            NOT NULL,
            source_url          TEXT,
            is_verified         BOOLEAN         NOT NULL DEFAULT FALSE,
            verified_by         UUID            REFERENCES users(id) ON DELETE SET NULL,
            verified_at         TIMESTAMPTZ,
            correction_notes    TEXT,
            created_by          UUID            NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
            created_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
            updated_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_cpyq_exam_paper_question
                UNIQUE (exam_name, exam_year, exam_paper, question_number),
            CONSTRAINT chk_cpyq_exam_year_range
                CHECK (exam_year BETWEEN 1990 AND 2100),
            CONSTRAINT chk_cpyq_hash_format
                CHECK (question_text_hash ~ '^[0-9a-f]{64}$'),
            CONSTRAINT chk_cpyq_verified_requires_verifier
                CHECK (NOT (is_verified = TRUE AND verified_by IS NULL)),
            CONSTRAINT chk_cpyq_verified_at_consistency CHECK (
                (is_verified = TRUE  AND verified_at IS NOT NULL) OR
                (is_verified = FALSE AND verified_at IS NULL)
            ),
            CONSTRAINT chk_cpyq_question_number_not_empty
                CHECK (LENGTH(TRIM(question_number)) > 0),
            CONSTRAINT chk_cpyq_exam_paper_not_empty
                CHECK (LENGTH(TRIM(exam_paper)) > 0)
        )
    """)
    _e("""
        CREATE TRIGGER trg_canonical_pyqs_updated_at
            BEFORE UPDATE ON canonical_pyqs
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)


# ---------------------------------------------------------------------------
# 10. Paper tables
# ---------------------------------------------------------------------------

def _create_paper_tables() -> None:
    _e("""
        CREATE TABLE papers (
            id                      UUID              PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id               UUID              NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            title                   TEXT              NOT NULL,
            exam_type               exam_name_enum    NOT NULL,
            blueprint               JSONB             NOT NULL,
            seed                    BIGINT            NOT NULL,
            status                  paper_status_enum NOT NULL DEFAULT 'DRAFT',
            total_questions         INTEGER           NOT NULL DEFAULT 0,
            total_marks             NUMERIC(7, 2)     NOT NULL DEFAULT 0.00,
            answer_key_generated    BOOLEAN           NOT NULL DEFAULT FALSE,
            solutions_generated     BOOLEAN           NOT NULL DEFAULT FALSE,
            approved_by             UUID              REFERENCES users(id) ON DELETE SET NULL,
            approved_at             TIMESTAMPTZ,
            current_version         INTEGER           NOT NULL DEFAULT 1,
            is_deleted              BOOLEAN           NOT NULL DEFAULT FALSE,
            created_by              UUID              NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
            created_at              TIMESTAMPTZ       NOT NULL DEFAULT NOW(),
            updated_at              TIMESTAMPTZ       NOT NULL DEFAULT NOW(),
            CONSTRAINT chk_papers_version_positive
                CHECK (current_version >= 1),
            CONSTRAINT chk_papers_total_questions_non_negative
                CHECK (total_questions >= 0),
            CONSTRAINT chk_papers_total_marks_non_negative
                CHECK (total_marks >= 0),
            CONSTRAINT chk_papers_approved_consistency CHECK (
                (status = 'APPROVED'
                    AND approved_by IS NOT NULL
                    AND approved_at IS NOT NULL)
                OR status != 'APPROVED'
            ),
            CONSTRAINT chk_papers_title_not_empty
                CHECK (LENGTH(TRIM(title)) > 0)
        )
    """)
    _e("""
        CREATE TRIGGER trg_papers_updated_at
            BEFORE UPDATE ON papers
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)

    _e("""
        CREATE TABLE paper_questions (
            id                UUID                PRIMARY KEY DEFAULT gen_random_uuid(),
            paper_id          UUID                NOT NULL REFERENCES papers(id) ON DELETE RESTRICT,
            question_id       UUID                NOT NULL REFERENCES questions(id) ON DELETE RESTRICT,
            tenant_id         UUID                NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            position          INTEGER             NOT NULL,
            section           TEXT                NOT NULL,
            marks             NUMERIC(5, 2)       NOT NULL,
            marking_scheme_id UUID                REFERENCES marking_schemes(id) ON DELETE SET NULL,
            question_type     question_type_enum  NOT NULL,
            created_at        TIMESTAMPTZ         NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_pq_paper_position UNIQUE (paper_id, position),
            CONSTRAINT uq_pq_paper_question UNIQUE (paper_id, question_id),
            CONSTRAINT chk_pq_position_positive CHECK (position > 0),
            CONSTRAINT chk_pq_marks_positive    CHECK (marks > 0),
            CONSTRAINT chk_pq_section_not_empty
                CHECK (LENGTH(TRIM(section)) > 0)
        )
    """)

    _e("""
        CREATE TABLE paper_versions (
            id              UUID              PRIMARY KEY DEFAULT gen_random_uuid(),
            paper_id        UUID              NOT NULL REFERENCES papers(id) ON DELETE RESTRICT,
            tenant_id       UUID              NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            version_number  INTEGER           NOT NULL,
            title           TEXT              NOT NULL,
            status          paper_status_enum NOT NULL,
            total_questions INTEGER           NOT NULL,
            total_marks     NUMERIC(7, 2)     NOT NULL,
            full_snapshot   JSONB             NOT NULL,
            change_reason   TEXT,
            changed_by      UUID              NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
            changed_at      TIMESTAMPTZ       NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_pv_paper_version UNIQUE (paper_id, version_number),
            CONSTRAINT chk_pv_version_positive CHECK (version_number >= 1)
        )
    """)

    _e("""
        CREATE TABLE approval_logs (
            id           UUID              PRIMARY KEY DEFAULT gen_random_uuid(),
            paper_id     UUID              NOT NULL REFERENCES papers(id) ON DELETE RESTRICT,
            tenant_id    UUID              NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            action       TEXT              NOT NULL,
            from_status  paper_status_enum NOT NULL,
            to_status    paper_status_enum NOT NULL,
            performed_by UUID              NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
            performed_at TIMESTAMPTZ       NOT NULL DEFAULT NOW(),
            notes        TEXT,
            CONSTRAINT chk_al_action_valid CHECK (
                action IN (
                    'SUBMITTED', 'APPROVED', 'REJECTED',
                    'REVISION_REQUESTED', 'ARCHIVED'
                )
            ),
            CONSTRAINT chk_al_rejected_requires_notes
                CHECK (NOT (action = 'REJECTED'
                    AND (notes IS NULL OR TRIM(notes) = '')))
        )
    """)


# ---------------------------------------------------------------------------
# 11. Ingestion tables
# ---------------------------------------------------------------------------

def _create_ingestion_tables() -> None:
    _e("""
        CREATE TABLE ingestion_sets (
            id                  UUID                        PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id           UUID                        NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            set_name            TEXT                        NOT NULL,
            paper_type          ingestion_paper_type_enum   NOT NULL,
            source_format       source_format_enum          NOT NULL,
            question_pdf_path   TEXT                        NOT NULL,
            answer_key_pdf_path TEXT,
            solutions_pdf_path  TEXT,
            source_hash         TEXT,
            status              ingestion_set_status_enum   NOT NULL DEFAULT 'PENDING',
            notes               TEXT,
            is_deleted          BOOLEAN                     NOT NULL DEFAULT FALSE,
            created_by          UUID                        NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
            created_at          TIMESTAMPTZ                 NOT NULL DEFAULT NOW(),
            updated_at          TIMESTAMPTZ                 NOT NULL DEFAULT NOW(),
            CONSTRAINT chk_is_set_name_not_empty
                CHECK (LENGTH(TRIM(set_name)) > 0),
            CONSTRAINT chk_is_question_pdf_not_empty
                CHECK (LENGTH(TRIM(question_pdf_path)) > 0),
            CONSTRAINT chk_is_source_hash_format
                CHECK (source_hash IS NULL OR source_hash ~ '^[0-9a-f]{64}$'),
            CONSTRAINT uq_is_tenant_source_hash
                UNIQUE (tenant_id, source_hash)
        )
    """)
    _e("""
        CREATE TRIGGER trg_ingestion_sets_updated_at
            BEFORE UPDATE ON ingestion_sets
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)

    _e("""
        CREATE TABLE ingestion_jobs (
            id                   UUID                          PRIMARY KEY DEFAULT gen_random_uuid(),
            set_id               UUID                          NOT NULL REFERENCES ingestion_sets(id) ON DELETE RESTRICT,
            tenant_id            UUID                          NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            document_type        ingestion_document_type_enum  NOT NULL,
            file_path            TEXT                          NOT NULL,
            current_stage        ingestion_stage_enum,
            status               ingestion_job_status_enum     NOT NULL DEFAULT 'PENDING',
            retry_count          INTEGER                       NOT NULL DEFAULT 0,
            completed_stages     JSONB                         NOT NULL DEFAULT '[]'::JSONB,
            stage_results        JSONB                         NOT NULL DEFAULT '{}'::JSONB,
            questions_extracted  INTEGER                       NOT NULL DEFAULT 0,
            questions_ingested   INTEGER                       NOT NULL DEFAULT 0,
            page_count           INTEGER,
            celery_task_id       TEXT,
            started_at           TIMESTAMPTZ,
            completed_at         TIMESTAMPTZ,
            total_duration_ms    BIGINT,
            created_at           TIMESTAMPTZ                   NOT NULL DEFAULT NOW(),
            updated_at           TIMESTAMPTZ                   NOT NULL DEFAULT NOW(),
            CONSTRAINT chk_ij_file_path_not_empty
                CHECK (LENGTH(TRIM(file_path)) > 0),
            CONSTRAINT chk_ij_retry_count_non_negative
                CHECK (retry_count >= 0),
            CONSTRAINT chk_ij_questions_non_negative
                CHECK (questions_extracted >= 0 AND questions_ingested >= 0),
            CONSTRAINT chk_ij_ingested_lte_extracted
                CHECK (questions_ingested <= questions_extracted),
            CONSTRAINT chk_ij_started_at_consistency
                CHECK (status = 'PENDING' OR started_at IS NOT NULL),
            CONSTRAINT chk_ij_completed_at_terminal_only CHECK (
                completed_at IS NULL OR
                status IN ('COMPLETE', 'FAILED', 'REVIEW_QUEUE')
            )
        )
    """)
    _e("""
        CREATE TRIGGER trg_ingestion_jobs_updated_at
            BEFORE UPDATE ON ingestion_jobs
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)

    _e("""
        CREATE TABLE ingestion_errors (
            id              UUID                  PRIMARY KEY DEFAULT gen_random_uuid(),
            job_id          UUID                  NOT NULL REFERENCES ingestion_jobs(id) ON DELETE RESTRICT,
            tenant_id       UUID                  NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            stage           ingestion_stage_enum  NOT NULL,
            page_number     INTEGER,
            retry_attempt   INTEGER               NOT NULL DEFAULT 0,
            error_code      TEXT                  NOT NULL,
            error_message   TEXT                  NOT NULL,
            raw_context     JSONB                 NOT NULL DEFAULT '{}'::JSONB,
            is_resolved     BOOLEAN               NOT NULL DEFAULT FALSE,
            resolved_by     UUID                  REFERENCES users(id) ON DELETE SET NULL,
            resolved_at     TIMESTAMPTZ,
            resolution_note TEXT,
            created_at      TIMESTAMPTZ           NOT NULL DEFAULT NOW(),
            CONSTRAINT chk_ie_error_code_not_empty
                CHECK (LENGTH(TRIM(error_code)) > 0),
            CONSTRAINT chk_ie_error_message_not_empty
                CHECK (LENGTH(TRIM(error_message)) > 0),
            CONSTRAINT chk_ie_page_number_positive
                CHECK (page_number IS NULL OR page_number > 0),
            CONSTRAINT chk_ie_retry_attempt_non_negative
                CHECK (retry_attempt >= 0),
            CONSTRAINT chk_ie_resolved_requires_resolver
                CHECK (NOT (is_resolved = TRUE AND resolved_by IS NULL)),
            CONSTRAINT chk_ie_resolved_at_consistency CHECK (
                (is_resolved = TRUE  AND resolved_at IS NOT NULL) OR
                (is_resolved = FALSE AND resolved_at IS NULL)
            )
        )
    """)


# ---------------------------------------------------------------------------
# 12. Review and tracking tables
# ---------------------------------------------------------------------------

def _create_review_tracking_tables() -> None:
    _e("""
        CREATE TABLE review_queue (
            id               UUID                  PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id        UUID                  NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            question_id      UUID                  NOT NULL REFERENCES questions(id) ON DELETE RESTRICT,
            ingestion_job_id UUID                  REFERENCES ingestion_jobs(id) ON DELETE SET NULL,
            category         review_category_enum  NOT NULL,
            status           review_status_enum    NOT NULL DEFAULT 'PENDING',
            assigned_to      UUID                  REFERENCES users(id) ON DELETE SET NULL,
            assigned_at      TIMESTAMPTZ,
            due_at           TIMESTAMPTZ,
            sla_breached     BOOLEAN               NOT NULL DEFAULT FALSE,
            resolved_at      TIMESTAMPTZ,
            resolution       TEXT,
            escalated_to     UUID                  REFERENCES users(id) ON DELETE SET NULL,
            escalated_at     TIMESTAMPTZ,
            escalation_note  TEXT,
            reviewer_notes   TEXT,
            created_at       TIMESTAMPTZ           NOT NULL DEFAULT NOW(),
            updated_at       TIMESTAMPTZ           NOT NULL DEFAULT NOW(),
            CONSTRAINT chk_rq_assigned_consistency CHECK (
                (status = 'ASSIGNED'
                    AND assigned_to IS NOT NULL
                    AND assigned_at IS NOT NULL)
                OR status != 'ASSIGNED'
            ),
            CONSTRAINT chk_rq_resolved_consistency CHECK (
                (status = 'RESOLVED'
                    AND resolved_at IS NOT NULL
                    AND resolution IS NOT NULL)
                OR status != 'RESOLVED'
            ),
            CONSTRAINT chk_rq_escalated_consistency CHECK (
                (status = 'ESCALATED'
                    AND escalated_to IS NOT NULL
                    AND escalated_at IS NOT NULL)
                OR status != 'ESCALATED'
            ),
            CONSTRAINT chk_rq_resolution_not_empty
                CHECK (resolution IS NULL OR LENGTH(TRIM(resolution)) > 0)
        )
    """)
    _e("""
        CREATE TRIGGER trg_review_queue_updated_at
            BEFORE UPDATE ON review_queue
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)

    _e("""
        CREATE TABLE question_flags (
            id          UUID             PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id   UUID             NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            question_id UUID             NOT NULL REFERENCES questions(id) ON DELETE RESTRICT,
            flagged_by  UUID             NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
            flag_type   flag_type_enum   NOT NULL,
            description TEXT             NOT NULL,
            status      flag_status_enum NOT NULL DEFAULT 'OPEN',
            resolved_by UUID             REFERENCES users(id) ON DELETE SET NULL,
            resolved_at TIMESTAMPTZ,
            resolution  TEXT,
            created_at  TIMESTAMPTZ      NOT NULL DEFAULT NOW(),
            updated_at  TIMESTAMPTZ      NOT NULL DEFAULT NOW(),
            CONSTRAINT chk_qf_description_not_empty
                CHECK (LENGTH(TRIM(description)) > 0),
            CONSTRAINT chk_qf_resolved_consistency CHECK (
                (status = 'RESOLVED'
                    AND resolved_by  IS NOT NULL
                    AND resolved_at  IS NOT NULL
                    AND resolution   IS NOT NULL)
                OR status != 'RESOLVED'
            ),
            CONSTRAINT chk_qf_resolution_not_empty
                CHECK (resolution IS NULL OR LENGTH(TRIM(resolution)) > 0)
        )
    """)
    _e("""
        CREATE TRIGGER trg_question_flags_updated_at
            BEFORE UPDATE ON question_flags
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)

    _e("""
        CREATE TABLE batches (
            id            UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id     UUID        NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            name          TEXT        NOT NULL,
            description   TEXT,
            academic_year TEXT,
            is_active     BOOLEAN     NOT NULL DEFAULT TRUE,
            is_deleted    BOOLEAN     NOT NULL DEFAULT FALSE,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_batches_tenant_name UNIQUE (tenant_id, name),
            CONSTRAINT chk_batches_name_not_empty
                CHECK (LENGTH(TRIM(name)) > 0)
        )
    """)
    _e("""
        CREATE TRIGGER trg_batches_updated_at
            BEFORE UPDATE ON batches
            FOR EACH ROW EXECUTE FUNCTION set_updated_at()
    """)

    _e("""
        CREATE TABLE question_usage (
            id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id   UUID        NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            question_id UUID        NOT NULL REFERENCES questions(id) ON DELETE RESTRICT,
            paper_id    UUID        NOT NULL REFERENCES papers(id) ON DELETE RESTRICT,
            batch_id    UUID        REFERENCES batches(id) ON DELETE SET NULL,
            used_by     UUID        NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
            used_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)


# ---------------------------------------------------------------------------
# 13. Deferred foreign keys
# ---------------------------------------------------------------------------

def _apply_deferred_foreign_keys() -> None:
    _e("""
        ALTER TABLE question_metadata
            ADD CONSTRAINT fk_qm_syllabus_chapter
            FOREIGN KEY (syllabus_chapter_id)
            REFERENCES syllabus_chapters(id)
            ON DELETE RESTRICT
    """)
    _e("""
        ALTER TABLE question_sources
            ADD CONSTRAINT fk_qs_canonical_pyq
            FOREIGN KEY (canonical_pyq_id)
            REFERENCES canonical_pyqs(id)
            ON DELETE RESTRICT
    """)
    _e("""
        ALTER TABLE questions
            ADD CONSTRAINT fk_questions_ingestion_job
            FOREIGN KEY (ingestion_job_id)
            REFERENCES ingestion_jobs(id)
            ON DELETE RESTRICT
    """)


# ---------------------------------------------------------------------------
# 14. Indexes
# ---------------------------------------------------------------------------

def _create_indexes() -> None:
    # questions
    _e("""CREATE INDEX idx_q_sampler_base ON questions (tenant_id, question_type, subject)
            WHERE status = 'APPROVED' AND is_deleted = FALSE""")
    _e("""CREATE INDEX idx_q_official_pyq_pool ON questions (tenant_id, question_type)
            WHERE is_official_pyq = TRUE AND status = 'APPROVED' AND is_deleted = FALSE""")
    _e("""CREATE INDEX idx_q_ai_generated ON questions (tenant_id, is_ai_generated)
            WHERE is_ai_generated = TRUE AND is_deleted = FALSE""")
    _e("""CREATE INDEX idx_q_parent_question ON questions (parent_question_id)
            WHERE parent_question_id IS NOT NULL""")
    _e("""CREATE INDEX idx_q_ingestion_job ON questions (ingestion_job_id)
            WHERE ingestion_job_id IS NOT NULL""")
    _e("""CREATE INDEX idx_q_embedding_status ON questions (tenant_id, embedding_model_version, embedded_at)
            WHERE is_deleted = FALSE""")
    _e("""CREATE INDEX idx_q_tenant_status_created ON questions (tenant_id, status, created_at DESC)
            WHERE is_deleted = FALSE""")

    # question_metadata
    _e("""CREATE INDEX idx_qm_sampler_chapter_difficulty
            ON question_metadata (tenant_id, syllabus_chapter_id, difficulty)
            WHERE syllabus_chapter_id IS NOT NULL""")
    _e("""CREATE INDEX idx_qm_confidence ON question_metadata (tenant_id, question_confidence DESC)""")
    _e("""CREATE INDEX idx_qm_routing_decision ON question_metadata (tenant_id, routing_decision)
            WHERE routing_decision IS NOT NULL""")
    _e("""CREATE INDEX idx_qm_chapter_topic ON question_metadata (tenant_id, chapter, topic)
            WHERE chapter IS NOT NULL""")

    # question_sources
    _e("""CREATE INDEX idx_qs_official_pyq_exam_year ON question_sources (tenant_id, exam_name, exam_year)
            WHERE is_official_pyq = TRUE""")
    _e("""CREATE INDEX idx_qs_canonical_pyq_id ON question_sources (canonical_pyq_id)
            WHERE canonical_pyq_id IS NOT NULL""")
    _e("""CREATE INDEX idx_qs_tenant_source_type ON question_sources (tenant_id, source_type)""")
    _e("""CREATE INDEX idx_qs_superseded ON question_sources (tenant_id, is_superseded)
            WHERE is_superseded = TRUE""")

    # answer_keys
    _e("""CREATE INDEX idx_ak_tenant_unverified ON answer_keys (tenant_id)
            WHERE is_verified = FALSE""")

    # diagrams
    _e("""CREATE INDEX idx_diag_question_id ON diagrams (question_id) WHERE is_deleted = FALSE""")
    _e("""CREATE INDEX idx_diag_low_confidence ON diagrams (tenant_id, link_confidence)
            WHERE link_confidence < 0.600 AND is_deleted = FALSE""")

    # syllabus_chapters
    _e("""CREATE INDEX idx_sc_scope_query
            ON syllabus_chapters (syllabus_version_id, subject, sequence_order)""")
    _e("""CREATE INDEX idx_sc_tenant_exam_subject_name
            ON syllabus_chapters (tenant_id, exam_name, subject, chapter_name)
            WHERE is_deleted = FALSE""")

    # canonical_pyqs
    _e("""CREATE INDEX idx_cpyq_hash ON canonical_pyqs (question_text_hash)""")
    _e("""CREATE INDEX idx_cpyq_exam_year ON canonical_pyqs (exam_name, exam_year)""")

    # papers
    _e("""CREATE INDEX idx_papers_teacher_status
            ON papers (tenant_id, created_by, status, created_at DESC)
            WHERE is_deleted = FALSE""")
    _e("""CREATE INDEX idx_papers_tenant_exam_status
            ON papers (tenant_id, exam_type, status, created_at DESC)
            WHERE is_deleted = FALSE""")
    _e("""CREATE INDEX idx_papers_pending_approval
            ON papers (tenant_id, created_at DESC)
            WHERE status = 'DRAFT' AND is_deleted = FALSE""")

    # paper_questions
    _e("""CREATE INDEX idx_pq_paper_position ON paper_questions (paper_id, position)""")

    # approval_logs
    _e("""CREATE INDEX idx_al_paper_performed_at ON approval_logs (paper_id, performed_at)""")

    # marking_schemes
    _e("""CREATE INDEX idx_ms_exam_context
            ON marking_schemes (tenant_id, exam_name, exam_year, question_type_id)
            WHERE is_deleted = FALSE""")

    # ingestion_sets
    _e("""CREATE INDEX idx_is_tenant_status_created
            ON ingestion_sets (tenant_id, status, created_at DESC)
            WHERE is_deleted = FALSE""")

    # ingestion_jobs
    _e("""CREATE INDEX idx_ij_tenant_status_stage ON ingestion_jobs (tenant_id, status, current_stage)""")
    _e("""CREATE INDEX idx_ij_status_started_at ON ingestion_jobs (status, started_at)
            WHERE status = 'RUNNING'""")
    _e("""CREATE INDEX idx_ij_set_id ON ingestion_jobs (set_id)""")

    # ingestion_errors
    _e("""CREATE INDEX idx_ie_job_stage ON ingestion_errors (job_id, stage, created_at)""")
    _e("""CREATE INDEX idx_ie_tenant_unresolved ON ingestion_errors (tenant_id, created_at)
            WHERE is_resolved = FALSE""")
    _e("""CREATE INDEX idx_ie_tenant_error_code ON ingestion_errors (tenant_id, error_code, created_at)""")

    # review_queue
    _e("""CREATE INDEX idx_rq_tenant_status_created ON review_queue (tenant_id, status, created_at)""")
    _e("""CREATE INDEX idx_rq_assigned_to_status ON review_queue (assigned_to, status)
            WHERE assigned_to IS NOT NULL""")
    _e("""CREATE INDEX idx_rq_sla_monitoring ON review_queue (tenant_id, due_at, sla_breached)
            WHERE status NOT IN ('RESOLVED', 'ESCALATED')""")
    _e("""CREATE INDEX idx_rq_question_id ON review_queue (question_id, created_at)""")
    _e("""CREATE INDEX idx_rq_tenant_category_status ON review_queue (tenant_id, category, status)""")

    # question_flags
    _e("""CREATE INDEX idx_qf_question_status ON question_flags (question_id, status)""")
    _e("""CREATE INDEX idx_qf_tenant_status_created ON question_flags (tenant_id, status, created_at)""")

    # question_usage
    _e("""CREATE INDEX idx_qu_tenant_batch_used_at
            ON question_usage (tenant_id, batch_id, used_at DESC)
            WHERE batch_id IS NOT NULL""")
    _e("""CREATE INDEX idx_qu_tenant_question_used_at
            ON question_usage (tenant_id, question_id, used_at DESC)""")
    _e("""CREATE INDEX idx_qu_paper_id ON question_usage (paper_id)""")

    # question_versions
    _e("""CREATE INDEX idx_qv_question_history ON question_versions (question_id, changed_at DESC)""")

    # batches
    _e("""CREATE INDEX idx_batches_tenant_active ON batches (tenant_id, is_active)
            WHERE is_deleted = FALSE AND is_active = TRUE""")


# ---------------------------------------------------------------------------
# 15. Enable RLS
# ---------------------------------------------------------------------------

def _enable_rls() -> None:
    tables = [
        "tenants", "users", "roles", "permissions", "role_permissions",
        "tenant_settings", "questions", "question_versions",
        "question_metadata", "question_sources", "answer_keys",
        "solutions", "diagrams", "question_types", "marking_schemes",
        "syllabus_versions", "syllabus_chapters", "canonical_pyqs",
        "papers", "paper_questions", "paper_versions", "approval_logs",
        "ingestion_sets", "ingestion_jobs", "ingestion_errors",
        "review_queue", "question_flags", "batches", "question_usage",
    ]
    for t in tables:
        _e(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
        _e(f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")

    for t in ("question_versions", "paper_versions", "approval_logs", "question_usage"):
        _e(f"REVOKE UPDATE ON {t} FROM app_user")


# ---------------------------------------------------------------------------
# 16. RLS policies
# ---------------------------------------------------------------------------

def _create_rls_policies() -> None:

    def _tenant_policies(table: str) -> None:
        _e(f"""CREATE POLICY rls_select ON {table} FOR SELECT
                USING (tenant_id = current_tenant_id() OR is_super_admin())""")
        _e(f"""CREATE POLICY rls_insert ON {table} FOR INSERT
                WITH CHECK (tenant_id = current_tenant_id() OR is_super_admin())""")
        _e(f"""CREATE POLICY rls_update ON {table} FOR UPDATE
                USING   (tenant_id = current_tenant_id() OR is_super_admin())
                WITH CHECK (tenant_id = current_tenant_id() OR is_super_admin())""")
        _e(f"""CREATE POLICY rls_no_hard_delete ON {table}
                AS RESTRICTIVE FOR DELETE USING (FALSE)""")

    def _append_only_policies(table: str) -> None:
        _e(f"""CREATE POLICY rls_select ON {table} FOR SELECT
                USING (tenant_id = current_tenant_id() OR is_super_admin())""")
        _e(f"""CREATE POLICY rls_insert ON {table} FOR INSERT
                WITH CHECK (tenant_id = current_tenant_id() OR is_super_admin())""")
        _e(f"""CREATE POLICY rls_no_hard_delete ON {table}
                AS RESTRICTIVE FOR DELETE USING (FALSE)""")

    def _system_policies(table: str) -> None:
        _e(f"""CREATE POLICY rls_select ON {table} FOR SELECT
                USING (current_tenant_id() IS NOT NULL OR is_super_admin())""")
        _e(f"""CREATE POLICY rls_insert ON {table} FOR INSERT
                WITH CHECK (is_super_admin())""")
        _e(f"""CREATE POLICY rls_update ON {table} FOR UPDATE
                USING (is_super_admin()) WITH CHECK (is_super_admin())""")
        _e(f"""CREATE POLICY rls_no_hard_delete ON {table}
                AS RESTRICTIVE FOR DELETE USING (FALSE)""")

    # tenants
    _e("""CREATE POLICY rls_select ON tenants FOR SELECT
            USING (id = current_tenant_id() OR is_super_admin())""")
    _e("""CREATE POLICY rls_insert ON tenants FOR INSERT
            WITH CHECK (is_super_admin())""")
    _e("""CREATE POLICY rls_update ON tenants FOR UPDATE
            USING (id = current_tenant_id() OR is_super_admin())
            WITH CHECK (id = current_tenant_id() OR is_super_admin())""")
    _e("""CREATE POLICY rls_no_hard_delete ON tenants
            AS RESTRICTIVE FOR DELETE USING (FALSE)""")

    # users
    _e("""CREATE POLICY rls_select ON users FOR SELECT
            USING (tenant_id = current_tenant_id() OR is_super_admin())""")
    _e("""CREATE POLICY rls_insert ON users FOR INSERT
            WITH CHECK (tenant_id = current_tenant_id() OR is_super_admin())""")
    _e("""CREATE POLICY rls_update ON users FOR UPDATE
            USING (tenant_id = current_tenant_id() OR is_super_admin())
            WITH CHECK (tenant_id = current_tenant_id() OR is_super_admin())""")
    _e("""CREATE POLICY rls_no_hard_delete ON users
            AS RESTRICTIVE FOR DELETE USING (FALSE)""")

    # system-level (no tenant_id)
    for t in ("roles", "permissions", "role_permissions", "canonical_pyqs"):
        _system_policies(t)

    # standard tenant-scoped
    for t in (
        "tenant_settings", "questions", "question_metadata",
        "question_sources", "answer_keys", "solutions", "diagrams",
        "question_types", "marking_schemes", "syllabus_versions",
        "syllabus_chapters", "papers", "paper_questions",
        "ingestion_sets", "ingestion_jobs", "ingestion_errors",
        "review_queue", "question_flags", "batches",
    ):
        _tenant_policies(t)

    # append-only
    for t in ("question_versions", "paper_versions", "approval_logs", "question_usage"):
        _append_only_policies(t)


# ---------------------------------------------------------------------------
# 17. Seed data
# ---------------------------------------------------------------------------

def _seed_data() -> None:
    _e("""
        INSERT INTO roles (name, description) VALUES
            ('SUPER_ADMIN',    'Platform owner. Bypasses all tenant filters.'),
            ('COACHING_ADMIN', 'Institute admin. Manages ingestion, syllabus, users.'),
            ('TEACHER',        'Creates papers, searches questions, reviews variations.'),
            ('REVIEWER',       'Processes the review queue and resolves quality issues.')
        ON CONFLICT (name) DO NOTHING
    """)

    _e("""
        INSERT INTO permissions (name, description) VALUES
            ('tenants:create',        'Create new tenant accounts'),
            ('tenants:read',          'Read tenant configuration'),
            ('tenants:update',        'Update tenant settings'),
            ('users:manage',          'Create, update, deactivate users within tenant'),
            ('ingestion:trigger',     'Create ingestion sets and trigger jobs'),
            ('ingestion:read',        'View ingestion job status and errors'),
            ('ingestion:retry',       'Retry failed ingestion jobs'),
            ('ingestion:reprocess',   'Trigger bulk reprocessing operations'),
            ('syllabus:read',         'Read syllabus chapters and versions'),
            ('syllabus:manage',       'Create and update syllabus structure'),
            ('questions:read',        'Read question content and metadata'),
            ('questions:search',      'Run semantic and filter-based question search'),
            ('questions:update',      'Edit question content and metadata'),
            ('questions:approve',     'Approve questions from review queue'),
            ('questions:reject',      'Reject questions with required reason'),
            ('papers:create',         'Generate papers from blueprints'),
            ('papers:read',           'Read paper content and history'),
            ('papers:update',         'Modify draft papers'),
            ('papers:approve',        'Approve papers for use'),
            ('papers:export',         'Trigger PDF and DOCX export'),
            ('review:read',           'View review queue items'),
            ('review:assign',         'Assign review items to reviewers'),
            ('review:resolve',        'Resolve review items'),
            ('review:escalate',       'Escalate review items to senior reviewer'),
            ('variations:generate',   'Trigger AI variation generation for a question'),
            ('variations:approve',    'Approve or reject generated variations')
        ON CONFLICT (name) DO NOTHING
    """)

    # SUPER_ADMIN: all permissions
    _e("""
        INSERT INTO role_permissions (role_id, permission_id)
        SELECT r.id, p.id FROM roles r, permissions p
        WHERE r.name = 'SUPER_ADMIN'
        ON CONFLICT DO NOTHING
    """)

    # COACHING_ADMIN
    _e("""
        INSERT INTO role_permissions (role_id, permission_id)
        SELECT r.id, p.id FROM roles r
        JOIN permissions p ON p.name IN (
            'tenants:read', 'tenants:update', 'users:manage',
            'ingestion:trigger', 'ingestion:read', 'ingestion:retry', 'ingestion:reprocess',
            'syllabus:read', 'syllabus:manage',
            'questions:read', 'questions:search', 'questions:update',
            'questions:approve', 'questions:reject',
            'papers:create', 'papers:read', 'papers:update', 'papers:approve', 'papers:export',
            'review:read', 'review:assign', 'review:resolve', 'review:escalate'
        )
        WHERE r.name = 'COACHING_ADMIN'
        ON CONFLICT DO NOTHING
    """)

    # TEACHER
    _e("""
        INSERT INTO role_permissions (role_id, permission_id)
        SELECT r.id, p.id FROM roles r
        JOIN permissions p ON p.name IN (
            'questions:read', 'questions:search',
            'papers:create', 'papers:read', 'papers:update', 'papers:approve', 'papers:export',
            'review:read',
            'variations:generate', 'variations:approve'
        )
        WHERE r.name = 'TEACHER'
        ON CONFLICT DO NOTHING
    """)

    # REVIEWER
    _e("""
        INSERT INTO role_permissions (role_id, permission_id)
        SELECT r.id, p.id FROM roles r
        JOIN permissions p ON p.name IN (
            'questions:read', 'questions:approve', 'questions:reject',
            'review:read', 'review:assign', 'review:resolve', 'review:escalate'
        )
        WHERE r.name = 'REVIEWER'
        ON CONFLICT DO NOTHING
    """)


# ===========================================================================
# DOWNGRADE
# ===========================================================================

def downgrade() -> None:
    _e("DELETE FROM role_permissions")
    _e("DELETE FROM permissions")
    _e("DELETE FROM roles")

    for t in (
        "tenants", "users", "roles", "permissions", "role_permissions",
        "tenant_settings", "questions", "question_versions",
        "question_metadata", "question_sources", "answer_keys",
        "solutions", "diagrams", "question_types", "marking_schemes",
        "syllabus_versions", "syllabus_chapters", "canonical_pyqs",
        "papers", "paper_questions", "paper_versions", "approval_logs",
        "ingestion_sets", "ingestion_jobs", "ingestion_errors",
        "review_queue", "question_flags", "batches", "question_usage",
    ):
        for policy in ("rls_select", "rls_insert", "rls_update", "rls_no_hard_delete"):
            _e(f"DROP POLICY IF EXISTS {policy} ON {t}")

    _e("ALTER TABLE questions         DROP CONSTRAINT IF EXISTS fk_questions_ingestion_job")
    _e("ALTER TABLE question_sources  DROP CONSTRAINT IF EXISTS fk_qs_canonical_pyq")
    _e("ALTER TABLE question_metadata DROP CONSTRAINT IF EXISTS fk_qm_syllabus_chapter")

    for t in (
        "question_usage", "batches", "question_flags", "review_queue",
        "ingestion_errors", "ingestion_jobs", "ingestion_sets",
        "approval_logs", "paper_versions", "paper_questions", "papers",
        "canonical_pyqs", "syllabus_chapters", "syllabus_versions",
        "marking_schemes", "question_types", "diagrams", "solutions",
        "answer_keys", "question_sources", "question_metadata",
        "question_versions", "questions", "tenant_settings", "users",
        "role_permissions", "permissions", "roles", "tenants",
    ):
        _e(f"DROP TABLE IF EXISTS {t} CASCADE")

    _e("DROP FUNCTION IF EXISTS set_app_context(UUID, UUID, TEXT)")
    _e("DROP FUNCTION IF EXISTS is_super_admin()")
    _e("DROP FUNCTION IF EXISTS current_tenant_id()")
    _e("DROP FUNCTION IF EXISTS enforce_user_tenant_required()")
    _e("DROP FUNCTION IF EXISTS set_updated_at()")

    for t in (
        "flag_status_enum", "flag_type_enum",
        "review_status_enum", "review_category_enum",
        "paper_status_enum",
        "ingestion_set_status_enum", "ingestion_job_status_enum",
        "ingestion_stage_enum", "ingestion_document_type_enum",
        "ingestion_paper_type_enum",
        "diagram_type_enum", "exam_name_enum", "source_type_enum",
        "difficulty_enum", "question_status_enum",
        "source_format_enum", "question_type_enum", "role_name",
    ):
        _e(f"DROP TYPE IF EXISTS {t}")

    _e("DROP ROLE IF EXISTS app_user")
    _e("DROP ROLE IF EXISTS migration_user")
    _e("DROP EXTENSION IF EXISTS pgcrypto")
