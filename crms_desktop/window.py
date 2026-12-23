"""Main window: layout, navigation, drafts and upload; each screen lives in crms_desktop.views."""

from __future__ import annotations

import os
from datetime import date, datetime
from pathlib import Path
from typing import Optional

from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

import intake_sync
from api_worker import BackgroundRunner
from crms_desktop.messages import friendly_error, is_signed_out
from crms_desktop.views.bank import BankView
from crms_desktop.views.batches import BatchesView
from crms_desktop.views.classification import ClassificationView
from crms_desktop.views.dashboard import DashboardView
from crms_desktop.views.duplicates import DuplicatesView
from crms_desktop.views.imports import ImportsView
from crms_desktop.views.pairing import PairingView
from crms_desktop.views.session import SessionView
from crms_desktop.views.users import UsersView
from crms_desktop.views.verification import VerificationView
from crms_service_client import CRMSServiceClient, SessionInfo
from intake_sync import IntakeItem, PairedChildRecord


class CRMSIntakeStationWindow(
    DashboardView, ClassificationView, PairingView, BatchesView, SessionView, VerificationView, BankView,
    DuplicatesView, UsersView, ImportsView,
    QMainWindow
):
    NAV_SECTIONS = [
        "My work",
        "Dashboard",
        "Classification",
        "Pair & Assign ID",
        "Batches",
        "Failed Intake",
        "Verify Photos",
        "Bank Check",
        "Duplicates",
        "Import Excel",
        "Users",
        "Settings",
    ]

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("CRMS Child Records")
        self.resize(1240, 820)

        self.client = CRMSServiceClient(
            base_url=os.getenv("CRMS_API_URL", "http://127.0.0.1:8000"), verify=os.getenv("CRMS_API_CA")
        )
        self.runner = BackgroundRunner(self)

        self.session: Optional[SessionInfo] = None
        self.active_batch_id: Optional[str] = None
        self.intake_items: list[IntakeItem] = []
        self.failed_items: list[IntakeItem] = []
        self.paired_records: list[PairedChildRecord] = []
        self.current_pair_index: int = -1

        self.nav_buttons: dict[str, QPushButton] = {}
        self.pages: dict[str, QWidget] = {}

        root = QWidget()
        self.setCentralWidget(root)
        main_layout = QVBoxLayout(root)

        main_layout.addWidget(self._build_top_bar())

        body_layout = QHBoxLayout()
        body_layout.addWidget(self._build_nav_rail())

        self.content_stack_widget = QWidget()
        self.content_layout = QVBoxLayout(self.content_stack_widget)
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.addWidget(self.content_stack_widget, 1)

        main_layout.addLayout(body_layout, 1)

        self._init_pages()
        self._register_shortcuts()
        self._set_workspace_enabled(False)
        self.switch_section("Dashboard")
        self._restore_draft()

    def _draft_path(self) -> Path:
        return self._storage_root() / "drafts" / "intake_draft.json"

    def _save_draft(self) -> None:
        if not getattr(self, "_draft_restored", False):
            return  # building the window refreshes counters; saving then would wipe the saved draft
        try:
            intake_sync.save_draft(
                self._draft_path(), self.active_batch_id, self.intake_items, self.failed_items, self.paired_records
            )
        except OSError as exc:
            self.statusBar().showMessage(f"Couldn't save the intake draft: {exc}")

    def _restore_draft(self) -> None:
        try:
            draft = intake_sync.load_draft(self._draft_path(), IntakeItem, PairedChildRecord)
        except (OSError, ValueError, TypeError) as exc:
            bad = self._draft_path().with_name(f"intake_draft.unreadable-{datetime.now():%Y%m%d_%H%M%S}.json")
            try:
                self._draft_path().replace(bad)
            except OSError:  # locked by another program: leave it and don't autosave over it
                QMessageBox.warning(self, "Intake Draft", f"The intake draft can't be read or moved:\n{exc}")
                return
            QMessageBox.warning(self, "Intake Draft", f"Unreadable intake draft kept as\n{bad}\n\n{exc}")
            draft = None
        self._draft_restored = True
        if not draft:
            return
        self.active_batch_id = draft["active_batch_id"]
        self.intake_items, self.failed_items = draft["items"], draft["failed"]
        self.paired_records = draft["pairs"]
        self.current_pair_index = 0 if self.paired_records else -1
        self._rebuild_thumb_grid()
        self._rebuild_failed_list()
        self._refresh_pair_ui()
        self._refresh_counters()
        self.statusBar().showMessage(
            f"Restored intake draft: {len(self.intake_items)} files, {len(self.paired_records)} pairs"
        )

    def on_upload_pairs(self) -> None:
        if self.session is None:
            QMessageBox.warning(self, "Sign In Required", "Sign in before uploading.")
            return
        pending = [p for p in self.paired_records if p.confirmed and not p.uploaded]
        if not pending:
            self.statusBar().showMessage("No confirmed pairs waiting for upload")
            return
        area = pending[0].area_prefix
        if any(p.area_prefix != area for p in pending):
            QMessageBox.warning(self, "Upload", "Confirmed pairs span several areas; upload one area at a time.")
            return
        year = int(self.active_year_spin.value())
        items = {i.item_id: i for i in self.intake_items}
        batch_id = self.active_batch_id
        self.upload_pairs_btn.setEnabled(False)

        def run():
            source = getattr(self, "_import_source", "folder")
            bid = batch_id or self.client.create_batch(area, "photo_verification", year, source)["batch_id"]
            return bid, intake_sync.upload_pairs(self.client, bid, pending, items)

        self.runner.run(fn=run, on_success=self._on_upload_done, on_error=self._on_upload_failed)

    def _on_upload_done(self, res) -> None:
        batch_id, (done, problems) = res
        self.active_batch_id = batch_id
        self.upload_pairs_btn.setEnabled(True)
        self._refresh_counters()
        msg = f"Sent {done} child(ren). When the batch is complete, finish it on the Batches screen."
        self.activity_log.append(msg)
        if problems:
            QMessageBox.warning(self, "Send", msg + "\nNot sent:\n" + "\n".join(problems[:20]))
        self.statusBar().showMessage(msg)

    def _on_upload_failed(self, exc: Exception) -> None:
        self.upload_pairs_btn.setEnabled(True)
        self._save_draft()
        self._on_error(exc)

    def _storage_root(self) -> Path:
        raw = self.storage_root_edit.text().strip() if hasattr(self, "storage_root_edit") else r"C:\CRMS_Data"
        return Path(raw or r"C:\CRMS_Data")

    def _find_item(self, item_id: Optional[str]) -> Optional[IntakeItem]:
        if not item_id:
            return None
        for it in self.intake_items:
            if it.item_id == item_id:
                return it
        return None

    def _current_pair(self) -> Optional[PairedChildRecord]:
        if 0 <= self.current_pair_index < len(self.paired_records):
            return self.paired_records[self.current_pair_index]
        return None

    def _build_top_bar(self) -> QGroupBox:
        box = QGroupBox()
        layout = QHBoxLayout(box)

        self.session_label = QLabel("Not signed in")
        self.session_label.setStyleSheet("font-weight: bold;")
        self.active_year_spin = QSpinBox()
        self.active_year_spin.setRange(2000, 2050)
        self.active_year_spin.setValue(date.today().year)
        self.active_year_spin.setMaximumWidth(90)
        # One year for the whole app: the other screens' year boxes follow this one.
        self.active_year_spin.valueChanged.connect(self._follow_work_year)
        self.logout_btn = QPushButton("Sign out")
        self.logout_btn.setEnabled(False)

        layout.addWidget(self.session_label, 1)
        layout.addWidget(QLabel("Work year:"))
        layout.addWidget(self.active_year_spin)
        layout.addSpacing(12)
        layout.addWidget(self.logout_btn)

        self.logout_btn.clicked.connect(self.on_logout)
        return box

    def _follow_work_year(self, year: int) -> None:
        for spin in (getattr(self, "report_year_spin", None), getattr(self, "verify_year_spin", None),
                     getattr(self, "excel_year", None)):
            if spin is not None:
                spin.setValue(year)

    def _build_nav_rail(self) -> QGroupBox:
        rail = QGroupBox("Workflow")
        rail.setFixedWidth(190)
        layout = QVBoxLayout(rail)

        for name in self.NAV_SECTIONS:
            btn = QPushButton(name.replace("&", "&&"))  # a single & would underline the next letter
            btn.setCheckable(True)
            btn.setMinimumHeight(38)
            btn.clicked.connect(lambda checked=False, section=name: self.switch_section(section))
            self.nav_buttons[name] = btn
            layout.addWidget(btn)

        layout.addStretch(1)
        self._show_sections_for_role(None)
        return rail

    # Screens each role can use; the server refuses the rest, so showing them only invites errors.
    ROLE_SECTIONS = {
        "organizer": {"Dashboard", "Classification", "Pair & Assign ID", "Batches", "Failed Intake",
                      "Verify Photos", "Bank Check", "Duplicates", "Settings"},
        "admin": {"Dashboard", "Batches", "Verify Photos", "Bank Check", "Duplicates", "Import Excel", "Users",
                  "Settings"},
        "employee": {"My work", "Verify Photos", "Settings"},
    }
    # The screen each role starts on.
    HOME_SECTION = {"organizer": "Classification", "admin": "Dashboard", "employee": "My work"}

    def _show_sections_for_role(self, role: Optional[str]) -> None:
        allowed = self.ROLE_SECTIONS.get(role or "", {"Dashboard", "Settings"})
        for name, btn in self.nav_buttons.items():
            btn.setVisible(name in allowed)

    def _init_pages(self) -> None:
        self.pages["Dashboard"] = self._build_dashboard_page()
        self.pages["Classification"] = self._build_classification_page()
        self.pages["Pair & Assign ID"] = self._build_pair_assign_page()
        self.pages["Batches"] = self._build_batches_page()
        self.pages["My work"] = self._build_my_work_page()
        self.pages["Failed Intake"] = self._build_failed_intake_page()
        self.pages["Verify Photos"] = self._build_verification_page()
        self.pages["Bank Check"] = self._build_bank_page()
        self.pages["Duplicates"] = self._build_duplicates_page()
        self.pages["Import Excel"] = self._build_import_page()
        self.pages["Users"] = self._build_users_page()
        self.pages["Settings"] = self._build_settings_page()

        for page in self.pages.values():
            page.hide()
            self.content_layout.addWidget(page)

    def _register_shortcuts(self) -> None:
        QShortcut(QKeySequence("1"), self).activated.connect(
            lambda: self._classify_selected("Child Photos")
        )
        QShortcut(QKeySequence("2"), self).activated.connect(
            lambda: self._classify_selected("Application Forms")
        )
        QShortcut(QKeySequence("3"), self).activated.connect(
            lambda: self._classify_selected("Account Books")
        )
        QShortcut(QKeySequence("4"), self).activated.connect(
            lambda: self._classify_selected("Education Information")
        )

    def switch_section(self, section_name: str) -> None:
        for name, btn in self.nav_buttons.items():
            btn.setChecked(name == section_name)
        for name, page in self.pages.items():
            page.setVisible(name == section_name)
        if section_name == "Pair & Assign ID":
            self._sync_pair_area_prefix_default()
            self._refresh_pair_pool()
            if not self.paired_records and any(it.category == "Child Photos" for it in self.intake_items):
                self.on_suggest_pairs()
            else:
                self._refresh_pair_ui()
        if section_name == "Users":
            self.on_load_users()
        if section_name == "Settings":
            self.on_load_backup()
        if section_name == "Batches" and self.session is not None and self.batches_area_edit.text().strip():
            self.on_load_batches()
        if section_name == "My work" and self.session is not None:
            self.on_load_my_batches()
        self._refresh_counters()
        self.statusBar().showMessage(f"Section: {section_name}")

    def _set_workspace_enabled(self, enabled: bool) -> None:
        for name, page in self.pages.items():
            if name != "Settings":
                page.setEnabled(enabled)

    def _on_error(self, exc: Exception) -> None:
        self.refresh_health_btn.setEnabled(True)
        self.import_folder_btn.setEnabled(True)
        if hasattr(self, "btn_ai_classify"):
            self.btn_ai_classify.setEnabled(True)
        if hasattr(self, "ai_pair_btn"):
            self.ai_pair_btn.setEnabled(True)
        text, details = friendly_error(exc)
        if is_signed_out(exc) and self.session is not None:
            self._session_ended(text)
            return
        self.statusBar().showMessage(text.split("\n")[0])
        box = QMessageBox(QMessageBox.Warning, "CRMS", text, QMessageBox.Ok, self)
        box.setDetailedText(details)
        box.exec()

    def closeEvent(self, event) -> None:  # noqa: N802
        try:
            self.client.logout()
        except Exception:  # noqa: BLE001
            pass
        self.client.close()
        super().closeEvent(event)

