-- CRMS database schema: the Alembic baseline (revision 0001).
--
-- Don't run this file by hand and don't add to it: schema changes are new
-- Alembic revisions in migrations/versions/. Set up or upgrade a database with
--
--   set CRMS_MIGRATE_DATABASE_URL=postgresql+psycopg://postgres:PASSWORD@127.0.0.1:5432/crms_db
--   alembic upgrade head
--
-- The baseline is safe on an empty database and on the live crms_db made
-- before Alembic: every statement is IF NOT EXISTS, OR REPLACE or SET DEFAULT.
-- tests/test_schema.py checks that the result matches the models in main.py.

-- 0. Base tables the rest of the script builds on
CREATE TABLE IF NOT EXISTS public.region_areas (
    id SERIAL PRIMARY KEY,
    macro_region VARCHAR(50) NOT NULL,
    zone VARCHAR(100),
    woreda VARCHAR(100),
    area_code VARCHAR(10) NOT NULL UNIQUE,
    is_active BOOLEAN DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS public.users (
    user_id VARCHAR(36) PRIMARY KEY,
    username VARCHAR(50) NOT NULL UNIQUE,
    full_name VARCHAR(100) NOT NULL,
    role VARCHAR(30) NOT NULL,
    assigned_cluster VARCHAR(50),
    is_active BOOLEAN DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS public.children (
    child_id VARCHAR(30) PRIMARY KEY,
    area_id INTEGER NOT NULL REFERENCES public.region_areas(id),
    woreda VARCHAR(100),
    kebele VARCHAR(100),
    full_name VARCHAR(150) NOT NULL,
    status VARCHAR(20)
);

CREATE TABLE IF NOT EXISTS public.document_photos (
    doc_id VARCHAR(36) PRIMARY KEY,
    child_id VARCHAR(30) NOT NULL REFERENCES public.children(child_id),
    reporting_year INTEGER NOT NULL,
    doc_type VARCHAR(30) NOT NULL,
    original_filename VARCHAR(255) NOT NULL,
    standardized_filename VARCHAR(255) NOT NULL,
    storage_path VARCHAR(500) NOT NULL,
    revision_number INTEGER DEFAULT 1,
    is_active_revision BOOLEAN DEFAULT TRUE,
    uploaded_at TIMESTAMP WITHOUT TIME ZONE DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.unmatched_photos (
    id VARCHAR(36) PRIMARY KEY,
    original_filename VARCHAR(255) NOT NULL,
    storage_path VARCHAR(500) NOT NULL,
    area_code VARCHAR(20) NOT NULL,
    reporting_year INTEGER NOT NULL,
    reason VARCHAR(255),
    uploaded_by VARCHAR(50),
    uploaded_at TIMESTAMP WITHOUT TIME ZONE DEFAULT NOW(),
    is_resolved BOOLEAN DEFAULT FALSE,
    matched_child_id VARCHAR(30)
);

-- 1. Harden users table for auth, lockout, and forced password reset
ALTER TABLE public.users
    ADD COLUMN IF NOT EXISTS password_hash VARCHAR(255),
    ADD COLUMN IF NOT EXISTS failed_attempts INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS locked_until TIMESTAMP WITHOUT TIME ZONE,
    ADD COLUMN IF NOT EXISTS must_change_password BOOLEAN NOT NULL DEFAULT FALSE;

-- 2. Server-side sessions
CREATE TABLE IF NOT EXISTS public.sessions (
    session_token VARCHAR(128) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES public.users(user_id),
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    revoked_at TIMESTAMP WITHOUT TIME ZONE
);
CREATE INDEX IF NOT EXISTS ix_sessions_user_id ON public.sessions(user_id);

-- 3. Batches (organizer stage + employee work status + check constraint)
CREATE TABLE IF NOT EXISTS public.batches (
    batch_id VARCHAR(36) PRIMARY KEY,
    area_code VARCHAR(10) NOT NULL REFERENCES public.region_areas(area_code),
    task_type VARCHAR(50) NOT NULL,
    reporting_year INTEGER NOT NULL,
    intake_method VARCHAR(30) NOT NULL,
    stage VARCHAR(20) NOT NULL DEFAULT 'Draft',
    work_status VARCHAR(20),
    assigned_user_id VARCHAR(36) REFERENCES public.users(user_id),
    issues_acknowledged BOOLEAN NOT NULL DEFAULT FALSE,
    confirmed_at TIMESTAMP WITHOUT TIME ZONE,
    distributed_at TIMESTAMP WITHOUT TIME ZONE,
    completed_at TIMESTAMP WITHOUT TIME ZONE,
    completed_by VARCHAR(36) REFERENCES public.users(user_id),
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_batch_stage_values
        CHECK (stage IN ('Draft', 'Confirmed', 'Distributed')),
    CONSTRAINT chk_batch_work_status_values
        CHECK (work_status IS NULL OR work_status IN ('Not Started', 'In Progress', 'Completed')),
    CONSTRAINT chk_batch_stage_work_consistency
        CHECK (
            (stage = 'Draft' AND assigned_user_id IS NULL AND work_status IS NULL)
            OR (stage = 'Confirmed' AND work_status IS NULL)
            OR (stage = 'Distributed' AND assigned_user_id IS NOT NULL AND work_status IS NOT NULL)
        )
);
CREATE INDEX IF NOT EXISTS ix_batches_area_stage_status
    ON public.batches(area_code, stage, work_status);

-- 4. Child items inside a distributed batch
CREATE TABLE IF NOT EXISTS public.batch_children (
    batch_child_id VARCHAR(36) PRIMARY KEY,
    batch_id VARCHAR(36) NOT NULL REFERENCES public.batches(batch_id) ON DELETE CASCADE,
    child_id VARCHAR(30) NOT NULL REFERENCES public.children(child_id),
    sort_order INTEGER NOT NULL,
    work_state VARCHAR(20) NOT NULL DEFAULT 'Pending',
    failure_reason TEXT,
    processed_by VARCHAR(36) REFERENCES public.users(user_id),
    processed_at TIMESTAMP WITHOUT TIME ZONE,
    CONSTRAINT uq_batch_child UNIQUE (batch_id, child_id),
    CONSTRAINT chk_batch_child_state CHECK (work_state IN ('Pending', 'Done', 'Failed'))
);

-- 5. Extend document_photos for idempotency, integrity hash, matching state, and batch link
ALTER TABLE public.document_photos
    ADD COLUMN IF NOT EXISTS batch_id VARCHAR(36) REFERENCES public.batches(batch_id),
    ADD COLUMN IF NOT EXISTS match_status VARCHAR(20) NOT NULL DEFAULT 'unassociated',
    ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(100) UNIQUE,
    ADD COLUMN IF NOT EXISTS sha256_hash VARCHAR(64);

CREATE INDEX IF NOT EXISTS ix_document_photos_batch_child_year
    ON public.document_photos(batch_id, child_id, reporting_year);

-- 6. Optional region coverage assignments for employees
CREATE TABLE IF NOT EXISTS public.region_coverage (
    coverage_id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES public.users(user_id),
    area_code VARCHAR(10) NOT NULL REFERENCES public.region_areas(area_code),
    starts_on DATE NOT NULL,
    ends_on DATE NOT NULL,
    CONSTRAINT chk_coverage_dates CHECK (ends_on >= starts_on)
);
CREATE INDEX IF NOT EXISTS ix_region_coverage_user_area
    ON public.region_coverage(user_id, area_code);

-- 7. Append-only audit log and notifications
CREATE TABLE IF NOT EXISTS public.audit_logs (
    audit_id BIGSERIAL PRIMARY KEY,
    actor_user_id VARCHAR(36) REFERENCES public.users(user_id),
    action VARCHAR(80) NOT NULL,
    entity_type VARCHAR(50) NOT NULL,
    entity_id VARCHAR(64) NOT NULL,
    details_json TEXT,
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.notifications (
    notification_id VARCHAR(36) PRIMARY KEY,
    recipient_user_id VARCHAR(36) NOT NULL REFERENCES public.users(user_id),
    message TEXT NOT NULL,
    is_read BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW()
);

-- Enforce append-only behavior on audit_logs
CREATE OR REPLACE FUNCTION public.prevent_audit_mutation()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'audit_logs is append-only; % is not permitted', TG_OP;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_audit_logs_no_update_delete ON public.audit_logs;
CREATE TRIGGER trg_audit_logs_no_update_delete
BEFORE UPDATE OR DELETE ON public.audit_logs
FOR EACH ROW EXECUTE FUNCTION public.prevent_audit_mutation();

DROP TRIGGER IF EXISTS trg_audit_logs_no_truncate ON public.audit_logs;
CREATE TRIGGER trg_audit_logs_no_truncate
BEFORE TRUNCATE ON public.audit_logs
FOR EACH STATEMENT EXECUTE FUNCTION public.prevent_audit_mutation();

-- 8. Yearly child data and bank accounts (filled by scripts/import_excel.py).
-- Same definitions as the tables already in the live crms_db, so this is a
-- no-op there and creates them on a fresh install.
CREATE TABLE IF NOT EXISTS public.annual_records (
    annual_id VARCHAR(36) PRIMARY KEY,
    child_id VARCHAR(30) NOT NULL REFERENCES public.children(child_id),
    reporting_year INTEGER NOT NULL,
    child_age INTEGER,
    health_status VARCHAR(100),
    education_level VARCHAR(100),
    school_name VARCHAR(150),
    father_name VARCHAR(150),
    mother_name VARCHAR(150),
    guardian_name VARCHAR(150),
    means_of_income VARCHAR(150),
    collector_name VARCHAR(100),
    remarks TEXT,
    data_status VARCHAR(20),
    updated_at TIMESTAMP WITHOUT TIME ZONE
);

CREATE TABLE IF NOT EXISTS public.bank_accounts (
    account_id VARCHAR(36) PRIMARY KEY,
    child_id VARCHAR(30) NOT NULL UNIQUE REFERENCES public.children(child_id),
    beneficiary_name VARCHAR(150) NOT NULL,
    current_holder VARCHAR(150),
    current_number VARCHAR(50),
    current_branch VARCHAR(100),
    proposed_holder VARCHAR(150),
    proposed_number VARCHAR(50),
    proposed_branch VARCHAR(100),
    status VARCHAR(30),
    updated_at TIMESTAMP WITHOUT TIME ZONE
);

-- 9. Bring both kinds of database to the same schema (audit T0-4):
-- objects that so far existed only in the live crms_db, and defaults that
-- only a fresh install had.
ALTER TABLE public.children ADD COLUMN IF NOT EXISTS sex VARCHAR(10);
ALTER TABLE public.children ADD COLUMN IF NOT EXISTS birth_date DATE;
ALTER TABLE public.children ADD COLUMN IF NOT EXISTS registration_date DATE;

CREATE TABLE IF NOT EXISTS public.photo_verifications (
    verification_id VARCHAR(36) PRIMARY KEY,
    annual_id VARCHAR(36) NOT NULL REFERENCES public.annual_records(annual_id),
    current_photo_id VARCHAR(36) REFERENCES public.document_photos(doc_id),
    reference_photo_id VARCHAR(36) REFERENCES public.document_photos(doc_id),
    status VARCHAR(30),
    failure_reason VARCHAR(100),
    remarks TEXT,
    verified_by VARCHAR(36) REFERENCES public.users(user_id),
    verified_at TIMESTAMP WITHOUT TIME ZONE
);

CREATE INDEX IF NOT EXISTS ix_unmatched_photos_area_code ON public.unmatched_photos(area_code);
-- region_areas.area_code is UNIQUE, so the live database's extra index on it is redundant.
DROP INDEX IF EXISTS public.ix_region_areas_area_code;

ALTER TABLE public.document_photos ALTER COLUMN revision_number SET DEFAULT 1;
ALTER TABLE public.document_photos ALTER COLUMN is_active_revision SET DEFAULT TRUE;
ALTER TABLE public.document_photos ALTER COLUMN uploaded_at SET DEFAULT NOW();
ALTER TABLE public.region_areas ALTER COLUMN is_active SET DEFAULT TRUE;
ALTER TABLE public.unmatched_photos ALTER COLUMN uploaded_at SET DEFAULT NOW();
ALTER TABLE public.unmatched_photos ALTER COLUMN is_resolved SET DEFAULT FALSE;
ALTER TABLE public.users ALTER COLUMN is_active SET DEFAULT TRUE;
