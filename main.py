"""CRMS API entry point: `uvicorn main:app`.

The code lives in the crms package (audit T1-3):
  crms/config.py    settings and limits        crms/db.py        engine and table models
  crms/schemas.py   request bodies, enums      crms/files.py     safe paths, atomic copies, previews
  crms/security.py  passwords, sessions, roles, region access, audit log
  crms/routes/      session, admin, batches, review, employee, children endpoints
  crms/child_year.py  allowed child-year state changes

The names below are re-exported so scripts and tests can keep using `main.X`.
"""

import shutil  # noqa: F401  (tests patch main.shutil.disk_usage)
from pathlib import Path  # noqa: F401

from fastapi import FastAPI, HTTPException  # noqa: F401

from crms.config import (  # noqa: F401
    DATABASE_URL,
    LOG_DIR,
    ORGANIZED_DIR,
    ORIGINALS_DIR,
    PREVIEW_CACHE_DIR,
    STAGING_DIR,
    STORAGE_ROOT,
)
from crms.db import (  # noqa: F401
    AnnualRecord,
    AuditLog,
    BankAccount,
    Base,
    Batch,
    BatchChild,
    Child,
    ChildCode,
    DocumentPhoto,
    Notification,
    PhotoVerification,
    RegionArea,
    RegionCoverage,
    SessionLocal,
    SessionRecord,
    UnmatchedPhoto,
    User,
    engine,
    utcnow,
)
from crms.files import atomic_copy, build_preview, path_inside, safe_component, sha256_of  # noqa: F401
from crms.logs import log, request_log, setup_logging
from crms.routes import (
    admin,
    annual,
    backups,
    bank,
    batches,
    children,
    duplicates,
    employee,
    imports,
    reports,
    review,
    session,
    verification,
    worklist,
)
from crms.security import audit, has_region_access, hash_password, hash_session_token, verify_password  # noqa: F401

setup_logging(LOG_DIR)
if DATABASE_URL.split("://", 1)[-1].startswith("postgres:"):
    log.warning("DATABASE_URL signs in as the postgres superuser; use the crms_app login (create_app_role.sql)")

app = FastAPI(title="CRMS Document Receiving & Organizing Service", version="1.0.0")
app.middleware("http")(request_log)
for module in (session, admin, batches, review, employee, children, annual, verification, bank, reports, duplicates,
               worklist, backups, imports):
    app.include_router(module.router)
