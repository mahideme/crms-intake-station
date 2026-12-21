"""API log: one JSON line per request with a request ID, kept in rotating files (audit T2-4).

logs/crms-api.log holds at most 10 files of 10 MB. Every response carries X-Request-ID; a user
who reports an error can quote it, and the same ID is in the log line.
"""

import json
import logging
import re
import time
import uuid
from logging.handlers import RotatingFileHandler
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse

log = logging.getLogger("crms")
_SAFE_ID = re.compile(r"[A-Za-z0-9-]{1,64}")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = {"time": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"), "level": record.levelname,
                "msg": record.getMessage(), **getattr(record, "fields", {})}
        if record.exc_info:
            line["error"] = self.formatException(record.exc_info)
        return json.dumps(line, default=str)


def setup_logging(log_dir: Path) -> None:
    if any(isinstance(h, RotatingFileHandler) for h in log.handlers):
        return
    handler = RotatingFileHandler(log_dir / "crms-api.log", maxBytes=10 * 1024 * 1024, backupCount=10,
                                  encoding="utf-8")
    handler.setFormatter(JsonFormatter())
    log.addHandler(handler)
    log.setLevel(logging.INFO)


async def request_log(request: Request, call_next):
    given = request.headers.get("X-Request-ID", "")
    request_id = given if _SAFE_ID.fullmatch(given) else uuid.uuid4().hex
    fields = {"request_id": request_id, "method": request.method, "path": request.url.path,
              "client": request.client.host if request.client else None}
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        # Answer here, so the 500 still carries X-Request-ID for the person reporting it.
        log.exception("unhandled error", extra={"fields": fields})
        response = JSONResponse({"detail": "Internal server error"}, status_code=500)
    fields.update(status=response.status_code, ms=round((time.perf_counter() - start) * 1000, 1))
    log.info("request", extra={"fields": fields})
    response.headers["X-Request-ID"] = request_id
    return response
