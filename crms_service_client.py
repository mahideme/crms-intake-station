from __future__ import annotations

import ssl
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Union
from urllib.parse import urlsplit

import httpx

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class CRMSApiError(RuntimeError):
    def __init__(self, status_code: int, detail: Any, request_id: str = ""):
        self.status_code = status_code
        self.detail = detail
        self.request_id = request_id
        super().__init__(f"HTTP {status_code}: {detail}")


@dataclass
class SessionInfo:
    session_token: str
    user_id: str
    username: str
    full_name: str
    role: str
    assigned_cluster: Optional[str]
    must_change_password: bool = False


class CRMSServiceClient:
    def __init__(
        self, base_url: str = "http://127.0.0.1:8000", timeout: float = 30.0, verify: Union[str, bool, None] = None
    ) -> None:
        """verify: path of the host PC's crms.crt (CRMS_API_CA) when the API is on another PC."""
        self.base_url = base_url.rstrip("/")
        parts = urlsplit(self.base_url)
        if parts.scheme != "https" and parts.hostname not in LOOPBACK:
            raise ValueError("Use https:// for an API on another PC (README: HTTPS on the office network).")
        if isinstance(verify, str):
            verify = ssl.create_default_context(cafile=verify)
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout, verify=verify or True)
        self._token: Optional[str] = None
        self.session: Optional[SessionInfo] = None

    def close(self) -> None:
        self._client.close()

    def _headers(self, extra: Optional[dict[str, str]] = None) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if extra:
            headers.update(extra)
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict[str, Any]] = None,
        json: Optional[dict[str, Any]] = None,
        data: Optional[dict[str, Any]] = None,
        files: Optional[dict[str, Any]] = None,
        headers: Optional[dict[str, str]] = None,
        timeout: Any = httpx.USE_CLIENT_DEFAULT,
    ) -> httpx.Response:
        resp = self._client.request(
            method,
            path,
            params=params,
            json=json,
            data=data,
            files=files,
            headers=self._headers(headers),
            timeout=timeout,
        )
        if resp.status_code >= 400:
            try:
                detail: Any = resp.json()
            except ValueError:
                detail = resp.text
            if isinstance(detail, dict) and "detail" in detail:
                detail = detail["detail"]  # FastAPI wraps every error as {"detail": ...}
            raise CRMSApiError(resp.status_code, detail, resp.headers.get("X-Request-ID", ""))
        return resp

    # --- Health & Session ---

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/health").json()

    def login(self, username: str, password: str) -> SessionInfo:
        data = self._request("POST", "/session/login", json={"username": username, "password": password}).json()
        self._token = data["session_token"]
        info = SessionInfo(
            session_token=data["session_token"],
            user_id=data.get("user_id", ""),
            username=data.get("username", username),
            full_name=data.get("full_name", username),
            role=data.get("role", ""),
            assigned_cluster=data.get("assigned_cluster"),
            must_change_password=bool(data.get("must_change_password", False)),
        )
        self.session = info
        return info

    def logout(self) -> None:
        if self._token:
            try:
                self._request("POST", "/session/logout")
            finally:
                self._token = None
                self.session = None

    def change_password(self, current_password: str, new_password: str) -> None:
        self._request(
            "POST",
            "/session/change-password",
            json={"current_password": current_password, "new_password": new_password},
        )
        if self.session:
            self.session.must_change_password = False

    # --- Registry ---

    def lookup_child(self, child_id: str) -> Optional[dict[str, Any]]:
        """Return the registry record for child_id, or None if it isn't in the user's regions."""
        try:
            return self._request("GET", f"/children/{child_id}").json()
        except CRMSApiError as exc:
            if exc.status_code == 404:
                return None
            raise

    # --- Organizer Workflow ---

    def create_batch(
        self,
        area_code: str,
        task_type: str,
        reporting_year: int,
        intake_method: str = "folder",
    ) -> dict[str, Any]:
        payload = {
            "area_code": area_code,
            "task_type": task_type,
            "reporting_year": reporting_year,
            "intake_method": intake_method,
        }
        return self._request("POST", "/batches", json=payload).json()

    def upload_document(
        self,
        batch_id: str,
        file_path: str | Path,
        doc_type: str,
        idempotency_key: Optional[str] = None,
        filename: Optional[str] = None,
    ) -> dict[str, Any]:
        path = Path(file_path)
        key = idempotency_key or str(uuid.uuid4())
        with path.open("rb") as f:
            resp = self._request(
                "POST",
                f"/batches/{batch_id}/documents",
                data={"doc_type": doc_type},
                files={"file": (filename or path.name, f)},
                headers={"Idempotency-Key": key},
            )
        return resp.json()

    def confirm_document(self, doc_id: str, child_id: Optional[str] = None) -> dict[str, Any]:
        """Confirm one suggested document after a person has checked the child it is linked to."""
        payload: dict[str, Any] = {}
        if child_id is not None:
            payload["child_id"] = child_id
        return self._request("POST", f"/documents/{doc_id}/confirm", json=payload).json()

    def confirm_batch(self, batch_id: str, acknowledge_issues: bool = False) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/batches/{batch_id}/confirm",
            json={"acknowledge_issues": acknowledge_issues},
        ).json()

    def distribute_batch(self, batch_id: str, employee_user_id: str) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/batches/{batch_id}/distribute",
            json={"employee_user_id": employee_user_id},
        ).json()

    # --- Employee Workflow & Previews ---

    def get_next_child(self, batch_id: str) -> dict[str, Any]:
        return self._request("GET", f"/employee/batches/{batch_id}/next-child").json()

    def get_preview_bytes(self, doc_id: str, size: int = 600) -> bytes:
        return self._request("GET", f"/files/{doc_id}/preview", params={"size": size}).content

    def finish_child(
        self,
        batch_child_id: str,
        outcome: str = "done",
        failure_reason: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> dict[str, Any]:
        """Mark a child Done or Failed. A Failed outcome needs failure_reason
        (notes is accepted as an older name for it)."""
        payload: dict[str, Any] = {"outcome": outcome}
        reason = failure_reason if failure_reason is not None else notes
        if reason is not None:
            payload["failure_reason"] = reason
        return self._request("POST", f"/employee/batch-children/{batch_child_id}/finish", json=payload).json()

    # --- Photo verification (T3-2, T3-3) ---

    def verification_queue(self, area_code: str, year: int, state: str = "to_verify") -> list[dict[str, Any]]:
        params = {"area_code": area_code, "year": year, "state": state}
        return self._request("GET", "/verification-queue", params=params).json()

    def get_comparison(self, child_id: str, year: int) -> dict[str, Any]:
        return self._request("GET", f"/verification/{child_id}/{year}").json()

    def record_verification(self, child_id: str, year: int, outcome: str, photo_id: str,
                            note: str = "") -> dict[str, Any]:
        payload = {"outcome": outcome, "photo_id": photo_id, "note": note}
        return self._request("POST", f"/verification/{child_id}/{year}", json=payload).json()

    def reupload_photo(self, child_id: str, year: int, path: Path) -> dict[str, Any]:
        with path.open("rb") as f:
            files = {"file": (path.name, f, "application/octet-stream")}
            return self._request("POST", f"/verification/{child_id}/{year}/photo", files=files).json()

    def bank_queue(self, area_code: str, status: str = "pending_check") -> list[dict[str, Any]]:
        return self._request("GET", "/bank-queue", params={"area_code": area_code, "status": status}).json()

    def get_bank(self, child_id: str) -> dict[str, Any]:
        return self._request("GET", f"/bank/{child_id}").json()

    def propose_bank(self, child_id: str, holder: str, number: str, branch: str = "") -> dict[str, Any]:
        payload = {"holder": holder, "number": number, "branch": branch}
        return self._request("POST", f"/bank/{child_id}/proposal", json=payload).json()

    def check_bank(self, child_id: str, approve: bool, proposed_at: str, number: str = "",
                   note: str = "") -> dict[str, Any]:
        payload = {"approve": approve, "proposed_at": proposed_at, "number": number, "note": note}
        return self._request("POST", f"/bank/{child_id}/check", json=payload).json()

    def reveal_bank(self, child_id: str, reason: str) -> dict[str, Any]:
        return self._request("POST", f"/bank/{child_id}/reveal", json={"reason": reason}).json()

    def get_dashboard(self, year: int, area_code: str = "") -> dict[str, Any]:
        params: dict[str, Any] = {"year": year, **({"area_code": area_code} if area_code else {})}
        return self._request("GET", "/dashboard", params=params).json()

    def export_yearly(self, year: int, fmt: str = "xlsx", area_code: str = "") -> bytes:
        """fmt is xlsx (one row per child) or pdf (counts per area)."""
        if fmt not in ("xlsx", "pdf"):
            raise ValueError("fmt is xlsx or pdf")
        params: dict[str, Any] = {"year": year, **({"area_code": area_code} if area_code else {})}
        return self._request("GET", f"/exports/yearly.{fmt}", params=params).content

    def possible_duplicates(self, area_code: str) -> list[dict[str, Any]]:
        return self._request("GET", "/duplicates", params={"area_code": area_code}).json()

    def merge_children(self, keep_id: str, duplicate_id: str, note: str) -> dict[str, Any]:
        payload = {"duplicate_id": duplicate_id, "note": note}
        return self._request("POST", f"/children/{keep_id}/merge", json=payload).json()

    def list_users(self) -> list[dict[str, Any]]:
        return self._request("GET", "/admin/users").json()

    def create_user(self, username: str, full_name: str, role: str, area_code: str,
                    temporary_password: str) -> dict[str, Any]:
        payload = {"username": username, "full_name": full_name, "role": role,
                   "assigned_cluster": area_code or None, "temporary_password": temporary_password}
        return self._request("POST", "/admin/users", json=payload).json()

    def reset_user_password(self, user_id: str, temporary_password: str) -> dict[str, Any]:
        payload = {"temporary_password": temporary_password}
        return self._request("POST", f"/admin/users/{user_id}/reset-password", json=payload).json()

    def set_user_active(self, user_id: str, is_active: bool) -> dict[str, Any]:
        return self._request("POST", f"/admin/users/{user_id}/active", json={"is_active": is_active}).json()

    def change_role(self, user_id: str, role: str, area_code: str) -> dict[str, Any]:
        payload = {"role": role, "assigned_cluster": area_code or None}
        return self._request("POST", f"/admin/users/{user_id}/role", json=payload).json()

    def backup_status(self) -> dict[str, Any]:
        return self._request("GET", "/admin/backup").json()

    def set_backup_folder(self, folder: str) -> dict[str, Any]:
        return self._request("POST", "/admin/backup/folder", json={"folder": folder}).json()

    def run_backup(self) -> dict[str, Any]:
        return self._request("POST", "/admin/backup/run").json()

    def import_excel(self, kind: str, filename: str, workbook: bytes, year: Optional[int],
                     save: bool) -> dict[str, Any]:
        """kind is areas, accounts or children. Without save the file is only checked."""
        data: dict[str, Any] = {"save": str(save).lower(), **({"year": str(year)} if year else {})}
        return self._request("POST", f"/admin/import/{kind}", data=data, timeout=900,
                             files={"file": (filename, workbook, "application/octet-stream")}).json()

    def list_areas(self) -> list[dict[str, Any]]:
        return self._request("GET", "/admin/areas").json()

    def create_area(self, area_code: str, macro_region: str, zone: str = "", woreda: str = "") -> dict[str, Any]:
        payload = {"area_code": area_code, "macro_region": macro_region, "zone": zone or None, "woreda": woreda or None}
        return self._request("POST", "/admin/areas", json=payload).json()

    def set_area_active(self, area_code: str, is_active: bool) -> dict[str, Any]:
        return self._request("POST", f"/admin/areas/{area_code}/active", json={"is_active": is_active}).json()

    # --- Batch lists (organizer, admin) and an employee's own batches ---

    def list_batches(self, area_code: str, year: Optional[int] = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"area_code": area_code}
        if year is not None:
            params["year"] = year
        return self._request("GET", "/batches", params=params).json()

    def area_employees(self, area_code: str) -> list[dict[str, Any]]:
        return self._request("GET", "/area-employees", params={"area_code": area_code}).json()

    def my_batches(self) -> list[dict[str, Any]]:
        return self._request("GET", "/employee/batches").json()
