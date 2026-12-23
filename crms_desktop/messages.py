"""Turn errors into plain words for staff; the technical part goes in a Details box for the developer."""

from __future__ import annotations

import ssl
from typing import Any

import httpx

from crms_service_client import LOOPBACK, CRMSApiError

NO_SERVER = ("Can't reach the CRMS server.\n\n"
             "Check that the main office PC is switched on and CRMS is running on it, "
             "and that this PC is connected to the office network.")

NO_SERVER_HERE = ("CRMS isn't running on this computer.\n\n"
                  "Just trying it out? Close this window and double-click \"Try CRMS\" in the CRMS folder. "
                  "If CRMS is installed here, restart the computer.")

# Server messages that are too technical for staff, in the words staff use.
PLAIN = {
    "Invalid credentials": "Wrong user name or password.",
    "Account temporarily locked due to failed attempts":
        "This account is locked for 15 minutes after too many wrong passwords. "
        "Wait and try again, or ask your admin to reset the password.",
    "Session invalid or expired": "You were signed out. Please sign in again.",
    "Session timed out due to inactivity": "You were signed out after 30 minutes without activity. "
                                           "Please sign in again.",
    "User inactive or not found": "This account is switched off. Ask your admin.",
    "Region access denied": "That belongs to an area you are not assigned to.",
    "Not authorized for this batch": "That folder of photos is assigned to someone else.",
    "Batch not found": "That folder of photos no longer exists. Reload the list.",
    "Batch is not active for work": "That folder of photos is closed for work.",
    "Unsupported file type": "This kind of file can't be used. Use JPG, PNG, TIFF or PDF.",
    "File exceeds size limit": "This file is too big (25 MB at most).",
    "Current password is wrong": "The current password is wrong.",
    "Insufficient role permission": "Your account can't do this. Ask your admin if you need it.",
    "This file is not a readable image": "This file is damaged or is not a photo. Check it and scan it again.",
    "Internal server error": "Something went wrong on the CRMS server.",
}

# Pydantic's field errors, in staff words.
FIELD_PLAIN = {
    "string_pattern_mismatch": "is not in the right format",
    "missing": "is required",
    "string_too_short": "is too short",
    "string_too_long": "is too long",
}

SIGNED_OUT = {401}


def _detail_text(detail: Any) -> str:
    """FastAPI sends a string, a list of field problems (422), or a dict (health)."""
    if isinstance(detail, str):
        return PLAIN.get(detail, detail)
    if isinstance(detail, list):
        lines = []
        for item in detail:
            if isinstance(item, dict):
                field = " ".join(str(p) for p in item.get("loc", [])[1:]) or "a field"
                msg = FIELD_PLAIN.get(item.get("type", ""), item.get("msg", "not valid"))
                lines.append(f"{field.replace('_', ' ')}: {msg}")
            else:
                lines.append(str(item))
        return "Please check what you typed:\n" + "\n".join(lines)
    if isinstance(detail, dict):
        problems = detail.get("problems") or []
        if problems:
            return "The CRMS server has a problem: " + "; ".join(map(str, problems)) + ". Tell your admin."
        return str(detail.get("detail", detail))
    return str(detail)


def _is_this_pc(exc: httpx.RequestError) -> bool:
    try:
        return exc.request.url.host in LOOPBACK
    except RuntimeError:  # the error carries no request
        return False


def friendly_error(exc: Exception) -> tuple[str, str]:
    """(message for staff, technical details for the developer)."""
    details = f"{type(exc).__name__}: {exc}"
    if isinstance(exc, CRMSApiError):
        if exc.request_id:
            details += f"\nRequest ID: {exc.request_id} (find it in the server log)"
        code = exc.status_code
        text = _detail_text(exc.detail)
        if code == 403 and text == "Password change required":
            return "You need to set a new password first. Sign out and sign in again.", details
        if code >= 500 and code != 503:
            return ("Something went wrong on the CRMS server. Try again; if it happens again, "
                    "tell your admin and give them the details below."), details
        return text, details
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        if isinstance(exc.__context__, ssl.SSLError) or "CERTIFICATE" in str(exc).upper():
            return ("This PC doesn't trust the CRMS server's certificate. "
                    "Ask your admin to set up the certificate on this PC."), details
        return (NO_SERVER_HERE if _is_this_pc(exc) else NO_SERVER), details
    if isinstance(exc, httpx.TimeoutException):
        return "The CRMS server is taking too long to answer. Try again in a minute.", details
    if isinstance(exc, httpx.HTTPError):
        return NO_SERVER, details
    if isinstance(exc, OSError):
        return f"Windows couldn't open or save a file: {exc.strerror or exc}", details
    return "Something went wrong. If it happens again, tell your admin and give them the details below.", details


def is_signed_out(exc: Exception) -> bool:
    return isinstance(exc, CRMSApiError) and exc.status_code in SIGNED_OUT
