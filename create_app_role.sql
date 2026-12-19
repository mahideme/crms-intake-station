-- Least-privilege database role for the CRMS API (audit T0-7, SEC-06).
--
-- Run this as the database owner (e.g. postgres), AFTER `alembic upgrade head`,
-- and again whenever a migration adds a table:
--
--   psql -v ON_ERROR_STOP=1 -U postgres -d crms_db -f create_app_role.sql
--
-- Then give the role a password once (it is never stored in this repo):
--
--   psql -U postgres -d crms_db -c "\password crms_app"
--
-- and point DATABASE_URL in .env at crms_app instead of postgres.
--
-- What crms_app can do: read and write rows in the CRMS tables, and only
-- read and add rows in audit_logs. What it cannot do: TRUNCATE, DROP, ALTER
-- or CREATE anything, or change or delete audit records. Schema changes keep
-- being made by the owner with Alembic migrations.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'crms_app') THEN
        CREATE ROLE crms_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION;
    END IF;
END
$$;

-- Nobody but the owner may create objects in the schema.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO crms_app;

-- Start from nothing, then grant only what the API needs.
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM crms_app;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM crms_app;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO crms_app;
REVOKE UPDATE, DELETE ON public.audit_logs FROM crms_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO crms_app;

-- Bank accounts (audit T3-4): the API reads and writes only the encrypted
-- numbers, last 4 digits and lookup hash. The plain-text number columns, which
-- hold numbers only between an import and scripts/encrypt_bank_numbers.py, stay
-- closed to it. Rows are never deleted by the API (a merge moves child_id).
REVOKE ALL ON public.bank_accounts FROM crms_app;
GRANT SELECT (account_id, child_id, beneficiary_name, current_holder, current_branch,
              current_number_enc, current_last4, current_number_hash, proposed_holder,
              proposed_branch, proposed_number_enc, proposed_last4, proposed_by, proposed_at,
              checked_by, checked_at, check_note, status, updated_at),
      INSERT (account_id, child_id, beneficiary_name, current_holder, current_branch,
              current_number_enc, current_last4, current_number_hash, proposed_holder,
              proposed_branch, proposed_number_enc, proposed_last4, proposed_by, proposed_at,
              checked_by, checked_at, check_note, status, updated_at),
      UPDATE (child_id, beneficiary_name, current_holder, current_branch, current_number_enc,
              current_last4, current_number_hash, proposed_holder, proposed_branch,
              proposed_number_enc, proposed_last4, proposed_by, proposed_at, checked_by,
              checked_at, check_note, status, updated_at)
   ON public.bank_accounts TO crms_app;
