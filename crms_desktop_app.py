from __future__ import annotations

import hashlib
import os
import re
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QIntValidator, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

import intake_sync
from ai_assistant import AIClassificationResult, classify_item_4_tasks
from api_worker import BackgroundRunner
from crms_service_client import CRMSApiError, CRMSServiceClient, SessionInfo
from intake_sync import IntakeItem, PairedChildRecord

load_dotenv()


SUPPORTED_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp", ".pdf"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"}
CATEGORIES = [
    "Unclassified",
    "Child Photos",
    "Application Forms",
    "Account Books",
    "Education Information",
]


def _stem_key(filename: str) -> str:
    stem = Path(filename).stem.lower()
    cleaned = re.sub(r"(?:^|[_-])(code|portrait|photo|img|scan|front|back)(?:$|[_-])", "_", stem)
    cleaned = re.sub(r"[^a-z0-9]+", "_", cleaned).strip("_")
    return cleaned


class ClickablePreviewLabel(QLabel):
    """QLabel that emits a callback on double-click for full-resolution inspection."""

    def __init__(self, text: str = "", on_double_click=None) -> None:
        super().__init__(text)
        self._on_double_click = on_double_click
        self.setCursor(Qt.PointingHandCursor)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if callable(self._on_double_click):
            self._on_double_click()
        super().mouseDoubleClickEvent(event)


class FullResPairInspectorDialog(QDialog):
    """Large side-by-side full-resolution inspector for reading child codes and comparing photos."""

    def __init__(
        self,
        parent: QWidget,
        child_id_label: str,
        code_item: Optional[IntakeItem],
        portrait_item: Optional[IntakeItem],
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Full-Resolution Photo Inspector — {child_id_label or 'Unassigned Pair'}")
        self.resize(1280, 820)

        code_exists = code_item is not None and Path(code_item.source_path).exists()
        portrait_exists = portrait_item is not None and Path(portrait_item.source_path).exists()
        self._code_pm = QPixmap(code_item.source_path) if code_exists else QPixmap()
        self._portrait_pm = QPixmap(portrait_item.source_path) if portrait_exists else QPixmap()
        self._zoom_percent = 100
        self._fit_mode = True

        layout = QVBoxLayout(self)

        controls = QHBoxLayout()
        self.btn_fit = QPushButton("Fit to Window")
        self.btn_100 = QPushButton("100% Native")
        self.btn_150 = QPushButton("150%")
        self.btn_200 = QPushButton("200%")
        self.btn_300 = QPushButton("300%")
        self.zoom_info = QLabel("Zoom: Fit")

        controls.addWidget(self.btn_fit)
        controls.addWidget(self.btn_100)
        controls.addWidget(self.btn_150)
        controls.addWidget(self.btn_200)
        controls.addWidget(self.btn_300)
        controls.addSpacing(12)
        controls.addWidget(self.zoom_info)
        controls.addStretch(1)
        layout.addLayout(controls)

        panes = QHBoxLayout()

        # Left pane: CODE photo
        left_box = QGroupBox("Slot 1: CODE Photo (Full Resolution)")
        left_v = QVBoxLayout(left_box)
        self.code_meta = QLabel(self._format_meta(code_item, self._code_pm))
        self.code_scroll = QScrollArea()
        self.code_scroll.setWidgetResizable(False)
        self.code_scroll.setAlignment(Qt.AlignCenter)
        self.code_scroll.setStyleSheet("background: #141414;")
        self.code_img_label = QLabel("No CODE photo")
        self.code_img_label.setAlignment(Qt.AlignCenter)
        self.code_img_label.setStyleSheet("color: #ddd;")
        self.code_scroll.setWidget(self.code_img_label)
        left_v.addWidget(self.code_meta)
        left_v.addWidget(self.code_scroll, 1)

        # Right pane: PORTRAIT photo
        right_box = QGroupBox("Slot 2: PORTRAIT Photo (Full Resolution)")
        right_v = QVBoxLayout(right_box)
        self.portrait_meta = QLabel(self._format_meta(portrait_item, self._portrait_pm))
        self.portrait_scroll = QScrollArea()
        self.portrait_scroll.setWidgetResizable(False)
        self.portrait_scroll.setAlignment(Qt.AlignCenter)
        self.portrait_scroll.setStyleSheet("background: #141414;")
        self.portrait_img_label = QLabel("No PORTRAIT photo")
        self.portrait_img_label.setAlignment(Qt.AlignCenter)
        self.portrait_img_label.setStyleSheet("color: #ddd;")
        self.portrait_scroll.setWidget(self.portrait_img_label)
        right_v.addWidget(self.portrait_meta)
        right_v.addWidget(self.portrait_scroll, 1)

        panes.addWidget(left_box, 1)
        panes.addWidget(right_box, 1)
        layout.addLayout(panes, 1)

        self.btn_fit.clicked.connect(self._set_fit)
        self.btn_100.clicked.connect(lambda: self._set_zoom(100))
        self.btn_150.clicked.connect(lambda: self._set_zoom(150))
        self.btn_200.clicked.connect(lambda: self._set_zoom(200))
        self.btn_300.clicked.connect(lambda: self._set_zoom(300))

        self._render_images()

    @staticmethod
    def _format_meta(item: Optional[IntakeItem], pm: QPixmap) -> str:
        if not item:
            return "File: None"
        if pm.isNull():
            return f"File: {item.filename} (Unreadable)"
        return f"File: {item.filename} | Resolution: {pm.width()} x {pm.height()} px"

    def _set_fit(self) -> None:
        self._fit_mode = True
        self.zoom_info.setText("Zoom: Fit")
        self._render_images()

    def _set_zoom(self, percent: int) -> None:
        self._fit_mode = False
        self._zoom_percent = percent
        self.zoom_info.setText(f"Zoom: {percent}%")
        self._render_images()

    def _apply_pm(self, pm: QPixmap, label: QLabel, scroll: QScrollArea, empty_text: str) -> None:
        if pm.isNull():
            label.setPixmap(QPixmap())
            label.setText(empty_text)
            label.adjustSize()
            return
        if self._fit_mode:
            avail = scroll.viewport().size() - QSize(12, 12)
            w = max(240, avail.width())
            h = max(240, avail.height())
            scaled = pm.scaled(w, h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        else:
            factor = self._zoom_percent / 100.0
            scaled = pm.scaled(
                int(pm.width() * factor),
                int(pm.height() * factor),
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
        label.setPixmap(scaled)
        label.resize(scaled.size())

    def _render_images(self) -> None:
        self._apply_pm(self._code_pm, self.code_img_label, self.code_scroll, "No CODE photo")
        self._apply_pm(self._portrait_pm, self.portrait_img_label, self.portrait_scroll, "No PORTRAIT photo")

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._fit_mode:
            self._render_images()


def _scan_and_prepare_folder(
    folder_path: str,
    cache_dir: str,
) -> tuple[list[IntakeItem], list[IntakeItem]]:
    """Background worker task: scan files, hash, check readability, build cached thumbnails."""
    root = Path(folder_path)
    thumb_root = Path(cache_dir)
    thumb_root.mkdir(parents=True, exist_ok=True)

    seen_hashes: set[str] = set()
    ready_items: list[IntakeItem] = []
    failed_items: list[IntakeItem] = []

    all_files = [
        p for p in sorted(root.rglob("*"))
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS
    ]

    for p in all_files:
        try:
            st = p.stat()
        except OSError as exc:
            failed_items.append(
                IntakeItem(
                    item_id=str(uuid.uuid4()),
                    source_path=str(p),
                    filename=p.name,
                    ext=p.suffix.lower(),
                    size_bytes=0,
                    modified_at="",
                    status="failed",
                    reason=f"Unreadable file metadata: {exc}",
                )
            )
            continue

        mod_iso = datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")

        if st.st_size == 0:
            failed_items.append(
                IntakeItem(
                    item_id=str(uuid.uuid4()),
                    source_path=str(p),
                    filename=p.name,
                    ext=p.suffix.lower(),
                    size_bytes=0,
                    modified_at=mod_iso,
                    status="failed",
                    reason="Zero-byte / empty file",
                )
            )
            continue

        h = hashlib.sha256()
        try:
            with p.open("rb") as fh:
                while True:
                    chunk = fh.read(1024 * 1024)
                    if not chunk:
                        break
                    h.update(chunk)
        except OSError as exc:
            failed_items.append(
                IntakeItem(
                    item_id=str(uuid.uuid4()),
                    source_path=str(p),
                    filename=p.name,
                    ext=p.suffix.lower(),
                    size_bytes=st.st_size,
                    modified_at=mod_iso,
                    status="failed",
                    reason=f"Read error while hashing: {exc}",
                )
            )
            continue

        digest = h.hexdigest()
        thumb_file = thumb_root / f"{digest[:24]}.jpg"
        thumb_str = ""
        meta: dict[str, Any] = {}

        if p.suffix.lower() in IMAGE_EXTS:
            img = QPixmap(str(p))
            if img.isNull():
                failed_items.append(
                    IntakeItem(
                        item_id=str(uuid.uuid4()),
                        source_path=str(p),
                        filename=p.name,
                        ext=p.suffix.lower(),
                        size_bytes=st.st_size,
                        modified_at=mod_iso,
                        sha256=digest,
                        status="failed",
                        reason="Corrupt or unsupported image pixels",
                    )
                )
                continue
            meta["width"] = img.width()
            meta["height"] = img.height()
            if not thumb_file.exists():
                scaled = img.scaled(160, 160, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                scaled.save(str(thumb_file), "JPG", quality=82)
            thumb_str = str(thumb_file)

        status = "duplicate" if digest in seen_hashes else "ready"
        reason = "Duplicate content hash in imported folder" if status == "duplicate" else ""
        seen_hashes.add(digest)

        ready_items.append(
            IntakeItem(
                item_id=str(uuid.uuid4()),
                source_path=str(p),
                filename=p.name,
                ext=p.suffix.lower(),
                size_bytes=st.st_size,
                modified_at=mod_iso,
                sha256=digest,
                thumb_path=thumb_str,
                category="Unclassified",
                status=status,
                reason=reason,
                meta=meta,
            )
        )

    return ready_items, failed_items


class CRMSIntakeStationWindow(QMainWindow):
    NAV_SECTIONS = [
        "Dashboard",
        "Classification",
        "Pair & Assign ID",
        "Review & Process",
        "Failed Intake",
        "Settings",
    ]

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("CRMS Intake Station — Desktop")
        self.resize(1240, 820)

        self.client = CRMSServiceClient(base_url=os.getenv("CRMS_API_URL", "http://127.0.0.1:8000"))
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
        self.statusBar().showMessage("Ready — sign in to connect to CRMS backend")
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
            bid = batch_id or self.client.create_batch(area, "photo_verification", year, "folder")["batch_id"]
            return bid, intake_sync.upload_pairs(self.client, bid, pending, items)

        self.runner.run(fn=run, on_success=self._on_upload_done, on_error=self._on_upload_failed)

    def _on_upload_done(self, res) -> None:
        batch_id, (done, problems) = res
        self.active_batch_id = batch_id
        self.upload_pairs_btn.setEnabled(True)
        self._refresh_counters()
        msg = f"Uploaded {done} pair(s) to batch {batch_id}."
        self.activity_log.append(msg)
        if problems:
            QMessageBox.warning(self, "Upload", msg + "\nNot uploaded:\n" + "\n".join(problems[:20]))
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

    # ---------------- Top Session & Year Bar ----------------

    def _build_top_bar(self) -> QGroupBox:
        box = QGroupBox("Session & Active Reporting Cycle")
        layout = QHBoxLayout(box)

        self.username_edit = QLineEdit(os.getenv("CRMS_DEFAULT_USER", ""))
        self.username_edit.setMaximumWidth(130)

        self.password_edit = QLineEdit(os.getenv("CRMS_DEFAULT_PASS", ""))
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.password_edit.setMaximumWidth(140)

        self.login_btn = QPushButton("Sign In")
        self.logout_btn = QPushButton("Sign Out")
        self.logout_btn.setEnabled(False)

        self.active_year_spin = QSpinBox()
        self.active_year_spin.setRange(2000, 2050)
        self.active_year_spin.setValue(2027)
        self.active_year_spin.setMaximumWidth(90)

        self.session_label = QLabel("Signed out")

        layout.addWidget(QLabel("User:"))
        layout.addWidget(self.username_edit)
        layout.addWidget(QLabel("Password:"))
        layout.addWidget(self.password_edit)
        layout.addWidget(self.login_btn)
        layout.addWidget(self.logout_btn)
        layout.addSpacing(12)
        layout.addWidget(QLabel("Work Year:"))
        layout.addWidget(self.active_year_spin)
        layout.addSpacing(12)
        layout.addWidget(self.session_label, 1)

        self.login_btn.clicked.connect(self.on_login)
        self.logout_btn.clicked.connect(self.on_logout)
        return box

    # ---------------- Left 6-Section Navigation ----------------

    def _build_nav_rail(self) -> QGroupBox:
        rail = QGroupBox("Workflow")
        rail.setFixedWidth(190)
        layout = QVBoxLayout(rail)

        for name in self.NAV_SECTIONS:
            btn = QPushButton(name)
            btn.setCheckable(True)
            btn.setMinimumHeight(38)
            btn.clicked.connect(lambda checked=False, section=name: self.switch_section(section))
            self.nav_buttons[name] = btn
            layout.addWidget(btn)

        layout.addStretch(1)
        return rail

    def _init_pages(self) -> None:
        self.pages["Dashboard"] = self._build_dashboard_page()
        self.pages["Classification"] = self._build_classification_page()
        self.pages["Pair & Assign ID"] = self._build_pair_assign_page()
        self.pages["Review & Process"] = self._build_placeholder_page(
            "Validate, Process Batch & Sync",
            "Stage 5–8: Validate pairs/IDs/duplicates/paths, write persistent intake manifest, copy & verify "
            "standardized files, and synchronize records with PostgreSQL.",
        )
        self.pages["Failed Intake"] = self._build_failed_intake_page()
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
        self._refresh_counters()
        self.statusBar().showMessage(f"Section: {section_name}")

    def _set_workspace_enabled(self, enabled: bool) -> None:
        for name, page in self.pages.items():
            if name != "Settings":
                page.setEnabled(enabled)

    # ---------------- Dashboard Page ----------------

    def _build_dashboard_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        kpi_group = QGroupBox("Current Batch & Database Status")
        grid = QGridLayout(kpi_group)

        self.kpi_batch_label = QLabel("Active Batch: None")
        self.kpi_backend_label = QLabel("Backend: Unknown")
        self.kpi_imported_label = QLabel("Imported / Classified: 0 / 0")
        self.kpi_failed_label = QLabel("Failed Intake Items: 0")

        self.refresh_health_btn = QPushButton("Check Backend Health")
        self.refresh_health_btn.clicked.connect(self.on_check_health)

        grid.addWidget(self.kpi_batch_label, 0, 0)
        grid.addWidget(self.kpi_backend_label, 0, 1)
        grid.addWidget(self.refresh_health_btn, 0, 2)
        grid.addWidget(self.kpi_imported_label, 1, 0)
        grid.addWidget(self.kpi_failed_label, 1, 1)

        excel_group = QGroupBox("Historical Excel (Up to 2026) & Annual Excel Reports (2027+)")
        ex_layout = QVBoxLayout(excel_group)

        row1 = QHBoxLayout()
        self.legacy_excel_edit = QLineEdit()
        self.legacy_excel_edit.setPlaceholderText("Select pre-2027 Excel workbook (.xlsx)...")
        self.browse_legacy_btn = QPushButton("Browse ≤2026 Excel")
        self.import_legacy_btn = QPushButton("Stage Legacy Import")
        row1.addWidget(self.legacy_excel_edit, 1)
        row1.addWidget(self.browse_legacy_btn)
        row1.addWidget(self.import_legacy_btn)

        row2 = QHBoxLayout()
        self.report_year_spin = QSpinBox()
        self.report_year_spin.setRange(2027, 2050)
        self.report_year_spin.setValue(2027)
        self.export_report_btn = QPushButton("Export Yearly Excel Report")
        row2.addWidget(QLabel("Report Year (2027+):"))
        row2.addWidget(self.report_year_spin)
        row2.addWidget(self.export_report_btn)
        row2.addStretch(1)

        ex_layout.addLayout(row1)
        ex_layout.addLayout(row2)

        self.activity_log = QTextEdit()
        self.activity_log.setReadOnly(True)
        self.activity_log.setPlaceholderText("Recent batch, migration, and report activity...")

        layout.addWidget(kpi_group)
        layout.addWidget(excel_group)
        layout.addWidget(self.activity_log, 1)

        self.browse_legacy_btn.clicked.connect(self.on_browse_legacy_excel)
        self.import_legacy_btn.clicked.connect(self.on_stage_legacy_excel)
        self.export_report_btn.clicked.connect(self.on_export_yearly_report)
        return page

    # ---------------- Stage 1 & 2: Classification Page ----------------

    def _build_classification_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        import_box = QGroupBox("Stage 1 — Import Folder (Originals Are Never Moved or Renamed on Import)")
        imp_layout = QHBoxLayout(import_box)

        self.import_area_edit = QLineEdit("ADG")
        self.import_area_edit.setMaximumWidth(80)
        self.import_source_combo = QComboBox()
        self.import_source_combo.addItems(["folder", "scanner", "usb_sd"])
        self.import_folder_btn = QPushButton("Import Folder...")
        self.batch_status_label = QLabel("Batch: None")

        imp_layout.addWidget(QLabel("Area:"))
        imp_layout.addWidget(self.import_area_edit)
        imp_layout.addWidget(QLabel("Source:"))
        imp_layout.addWidget(self.import_source_combo)
        imp_layout.addWidget(self.import_folder_btn)
        imp_layout.addWidget(self.batch_status_label, 1)

        classify_box = QGroupBox("Stage 2 — Classify Imported Documents (Shortcuts: 1–4)")
        cls_layout = QVBoxLayout(classify_box)

        filter_row = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Filter by filename...")
        self.category_filter_combo = QComboBox()
        self.category_filter_combo.addItems(["All"] + CATEGORIES)
        filter_row.addWidget(QLabel("Search:"))
        filter_row.addWidget(self.search_edit, 1)
        filter_row.addWidget(QLabel("Show:"))
        filter_row.addWidget(self.category_filter_combo)
        cls_layout.addLayout(filter_row)

        action_row = QHBoxLayout()
        self.btn_cat_1 = QPushButton("1: Child Photos")
        self.btn_cat_2 = QPushButton("2: Application Forms")
        self.btn_cat_3 = QPushButton("3: Account Books")
        self.btn_cat_4 = QPushButton("4: Education Information")
        self.btn_flag_failed = QPushButton("Flag Selected → Failed Intake")
        self.btn_ai_classify = QPushButton("Run AI (4 Tasks)")
        action_row.addWidget(self.btn_cat_1)
        action_row.addWidget(self.btn_cat_2)
        action_row.addWidget(self.btn_cat_3)
        action_row.addWidget(self.btn_cat_4)
        action_row.addWidget(self.btn_flag_failed)
        action_row.addWidget(self.btn_ai_classify)
        cls_layout.addLayout(action_row)

        self.counters_label = QLabel(
            "Total: 0 | Unclassified: 0 | Child Photos: 0 | Application Forms: 0 | "
            "Account Books: 0 | Education Information: 0 | Failed: 0"
        )
        self.counters_label.setWordWrap(True)
        cls_layout.addWidget(self.counters_label)

        self.thumb_grid = QListWidget()
        self.thumb_grid.setViewMode(QListWidget.IconMode)
        self.thumb_grid.setIconSize(QSize(120, 120))
        self.thumb_grid.setGridSize(QSize(155, 165))
        self.thumb_grid.setResizeMode(QListWidget.Adjust)
        self.thumb_grid.setSelectionMode(QListWidget.ExtendedSelection)
        self.thumb_grid.setMovement(QListWidget.Static)
        cls_layout.addWidget(self.thumb_grid, 1)

        layout.addWidget(import_box)
        layout.addWidget(classify_box, 1)

        self.import_folder_btn.clicked.connect(self.on_import_folder)
        self.search_edit.textChanged.connect(self._rebuild_thumb_grid)
        self.category_filter_combo.currentTextChanged.connect(self._rebuild_thumb_grid)
        self.btn_cat_1.clicked.connect(lambda: self._classify_selected("Child Photos"))
        self.btn_cat_2.clicked.connect(lambda: self._classify_selected("Application Forms"))
        self.btn_cat_3.clicked.connect(lambda: self._classify_selected("Account Books"))
        self.btn_cat_4.clicked.connect(lambda: self._classify_selected("Education Information"))
        self.btn_flag_failed.clicked.connect(self.on_flag_selected_failed)
        self.btn_ai_classify.clicked.connect(self.on_run_ai_classification)
        return page

    # ---------------- Stage 3 & 4: Pair & Assign ID Page ----------------

    def _build_pair_assign_page(self) -> QWidget:
        page = QWidget()
        main_layout = QHBoxLayout(page)

        left_widget = QWidget()
        left_widget.setMaximumWidth(340)
        left_panel = QVBoxLayout(left_widget)
        left_panel.setContentsMargins(0, 0, 0, 0)

        queue_box = QGroupBox("Child Records & Suggested Pairs")
        q_layout = QVBoxLayout(queue_box)

        q_btns = QHBoxLayout()
        self.suggest_pairs_btn = QPushButton("Suggest Pairs")
        self.ai_pair_btn = QPushButton("AI Read & Pair")
        self.new_pair_btn = QPushButton("+ New Record")
        self.upload_pairs_btn = QPushButton("Upload Confirmed Pairs")
        q_btns.addWidget(self.suggest_pairs_btn)
        q_btns.addWidget(self.ai_pair_btn)
        q_btns.addWidget(self.new_pair_btn)
        q_btns.addWidget(self.upload_pairs_btn)
        q_layout.addLayout(q_btns)


        self.pair_queue_list = QListWidget()
        q_layout.addWidget(self.pair_queue_list, 1)

        pool_box = QGroupBox("Unassigned Child Photos Pool")
        p_layout = QVBoxLayout(pool_box)
        self.child_photo_pool = QListWidget()
        self.child_photo_pool.setIconSize(QSize(56, 56))
        p_layout.addWidget(self.child_photo_pool, 1)

        assign_btns = QHBoxLayout()
        self.set_code_btn = QPushButton("Set Slot 1 (CODE)")
        self.set_portrait_btn = QPushButton("Set Slot 2 (PORTRAIT)")
        assign_btns.addWidget(self.set_code_btn)
        assign_btns.addWidget(self.set_portrait_btn)
        p_layout.addLayout(assign_btns)

        left_panel.addWidget(queue_box, 1)
        left_panel.addWidget(pool_box, 1)

        right_panel = QVBoxLayout()

        slots_box = QGroupBox("Stage 3 — Pair Child Photographs (Full-Res Previews; Double-Click to Inspect)")
        s_layout = QVBoxLayout(slots_box)

        zoom_row = QHBoxLayout()
        self.inspect_full_btn = QPushButton("Inspect Full-Res Side-by-Side")
        self.swap_slots_btn = QPushButton("Swap CODE ↔ PORTRAIT")
        self.clear_slots_btn = QPushButton("Clear Slots")
        self.zoom_slider = QSlider(Qt.Horizontal)
        self.zoom_slider.setRange(220, 520)
        self.zoom_slider.setValue(320)
        self.zoom_slider.setMaximumWidth(180)
        zoom_row.addWidget(self.inspect_full_btn)
        zoom_row.addWidget(self.swap_slots_btn)
        zoom_row.addWidget(self.clear_slots_btn)
        zoom_row.addStretch(1)
        zoom_row.addWidget(QLabel("Slot Size:"))
        zoom_row.addWidget(self.zoom_slider)
        s_layout.addLayout(zoom_row)

        pair_grid = QHBoxLayout()

        slot1_col = QVBoxLayout()
        self.slot1_title = QLabel("Slot 1: CODE Photo (Child Holding Code Card)")
        self.slot1_title.setStyleSheet("font-weight: bold;")
        self.slot1_preview = ClickablePreviewLabel("No CODE photo", on_double_click=self.on_open_full_inspector)
        self.slot1_preview.setAlignment(Qt.AlignCenter)
        self.slot1_preview.setMinimumSize(300, 300)
        self.slot1_preview.setToolTip("Double-click to open full-resolution side-by-side zoom inspector")
        self.slot1_preview.setStyleSheet("border: 1px solid #777; background: #1c1c1c; color: #ddd;")
        self.slot1_file_label = QLabel("File: None")
        self.slot1_file_label.setWordWrap(True)
        slot1_col.addWidget(self.slot1_title)
        slot1_col.addWidget(self.slot1_preview, 1)
        slot1_col.addWidget(self.slot1_file_label)

        slot2_col = QVBoxLayout()
        self.slot2_title = QLabel("Slot 2: PORTRAIT Photo (Child Portrait)")
        self.slot2_title.setStyleSheet("font-weight: bold;")
        self.slot2_preview = ClickablePreviewLabel("No PORTRAIT photo", on_double_click=self.on_open_full_inspector)
        self.slot2_preview.setAlignment(Qt.AlignCenter)
        self.slot2_preview.setMinimumSize(300, 300)
        self.slot2_preview.setToolTip("Double-click to open full-resolution side-by-side zoom inspector")
        self.slot2_preview.setStyleSheet("border: 1px solid #777; background: #1c1c1c; color: #ddd;")
        self.slot2_file_label = QLabel("File: None")
        self.slot2_file_label.setWordWrap(True)
        slot2_col.addWidget(self.slot2_title)
        slot2_col.addWidget(self.slot2_preview, 1)
        slot2_col.addWidget(self.slot2_file_label)

        pair_grid.addLayout(slot1_col, 1)
        pair_grid.addLayout(slot2_col, 1)
        s_layout.addLayout(pair_grid, 1)

        id_box = QGroupBox("Stage 4 — Assign Child ID (Locked Area Prefix + Numeric Digits Only)")
        id_layout = QVBoxLayout(id_box)

        id_row = QHBoxLayout()
        self.locked_prefix_edit = QLineEdit("ADG")
        self.locked_prefix_edit.setReadOnly(True)
        self.locked_prefix_edit.setMaximumWidth(80)
        self.locked_prefix_edit.setStyleSheet("background: #ececec; font-weight: bold;")

        self.child_digits_edit = QLineEdit()
        self.child_digits_edit.setPlaceholderText("Enter digits only, e.g. 1582")
        self.child_digits_edit.setValidator(QIntValidator(1, 999999999, self))
        self.child_digits_edit.setMaximumWidth(180)

        self.use_filename_digits_btn = QPushButton("Use Filename Digits")
        self.preview_child_id_label = QLabel("Child ID: —")
        self.preview_child_id_label.setStyleSheet("font-weight: bold;")

        self.confirm_pair_btn = QPushButton("Confirm Pair & Next (Enter)")
        self.confirm_pair_btn.setDefault(True)

        id_row.addWidget(QLabel("Area Prefix:"))
        id_row.addWidget(self.locked_prefix_edit)
        id_row.addWidget(QLabel("+"))
        id_row.addWidget(self.child_digits_edit)
        id_row.addWidget(self.use_filename_digits_btn)
        id_row.addWidget(self.preview_child_id_label)
        id_row.addStretch(1)
        id_row.addWidget(self.confirm_pair_btn)
        id_layout.addLayout(id_row)

        self.pair_validation_label = QLabel("Select or suggest a pair to begin.")
        self.pair_validation_label.setWordWrap(True)
        id_layout.addWidget(self.pair_validation_label)

        right_panel.addWidget(slots_box, 1)
        right_panel.addWidget(id_box)

        main_layout.addWidget(left_widget)
        main_layout.addLayout(right_panel, 1)

        self.suggest_pairs_btn.clicked.connect(self.on_suggest_pairs)
        self.upload_pairs_btn.clicked.connect(self.on_upload_pairs)
        self.new_pair_btn.clicked.connect(self.on_new_pair_record)
        self.pair_queue_list.currentRowChanged.connect(self.on_select_pair_row)
        self.set_code_btn.clicked.connect(lambda: self.on_assign_pool_to_slot("code"))
        self.set_portrait_btn.clicked.connect(lambda: self.on_assign_pool_to_slot("portrait"))
        self.inspect_full_btn.clicked.connect(self.on_open_full_inspector)
        self.swap_slots_btn.clicked.connect(self.on_swap_slots)
        self.clear_slots_btn.clicked.connect(self.on_clear_slots)
        self.zoom_slider.valueChanged.connect(self._on_zoom_changed)
        self.child_digits_edit.textChanged.connect(self.on_digits_changed)
        self.use_filename_digits_btn.clicked.connect(self.on_use_filename_digits)
        self.child_digits_edit.returnPressed.connect(self.on_confirm_pair_and_next)
        self.confirm_pair_btn.clicked.connect(self.on_confirm_pair_and_next)
        self.ai_pair_btn.clicked.connect(self.on_ai_read_and_suggest_pairs)
        return page

    def _build_failed_intake_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(
            QLabel(
                "Quarantined items (corrupt/unreadable files, duplicates, or manually flagged items) "
                "stay isolated from clean batch processing until resolved."
            )
        )
        self.failed_list = QListWidget()
        layout.addWidget(self.failed_list, 1)

        btn_row = QHBoxLayout()
        self.requeue_failed_btn = QPushButton("Return Selected to Unclassified Queue")
        btn_row.addWidget(self.requeue_failed_btn)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        self.requeue_failed_btn.clicked.connect(self.on_requeue_failed)
        return page

    def _build_settings_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        form_box = QGroupBox("Paths & Connection Settings")
        form = QFormLayout(form_box)

        self.api_url_edit = QLineEdit(os.getenv("CRMS_API_URL", "http://127.0.0.1:8000"))
        self.storage_root_edit = QLineEdit(r"C:\CRMS_Data")
        self.default_area_edit = QLineEdit("ADG")
        self.apply_settings_btn = QPushButton("Apply Connection URL")

        form.addRow("FastAPI Base URL:", self.api_url_edit)
        form.addRow("Local Data Root:", self.storage_root_edit)
        form.addRow("Default Area Code:", self.default_area_edit)
        form.addRow("", self.apply_settings_btn)

        layout.addWidget(form_box)
        layout.addStretch(1)

        self.apply_settings_btn.clicked.connect(self.on_apply_settings)
        return page

    def _build_placeholder_page(self, title: str, description: str) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        heading = QLabel(title)
        heading.setStyleSheet("font-size: 16px; font-weight: bold;")
        body = QLabel(description)
        body.setWordWrap(True)
        layout.addWidget(heading)
        layout.addWidget(body)
        layout.addStretch(1)
        return page

    # ---------------- Import & Classification Logic ----------------

    def on_import_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self,
            "Select Incoming Photographs / Documents Folder",
            str(self._storage_root()),
        )
        if not folder:
            return

        area = self.import_area_edit.text().strip().upper() or "ADG"
        year = int(self.active_year_spin.value())
        source_type = self.import_source_combo.currentText()
        cache_dir = str(self._storage_root() / "cache" / "thumbs")

        self.import_folder_btn.setEnabled(False)
        self.statusBar().showMessage(f"Scanning & hashing {folder} in background...")

        def run_import() -> tuple[Optional[str], list[IntakeItem], list[IntakeItem]]:
            batch_id: Optional[str] = self.active_batch_id
            if not batch_id and hasattr(self.client, "create_batch"):
                try:
                    resp = self.client.create_batch(area, "document_intake", year, source_type)
                    if isinstance(resp, dict):
                        batch_id = resp.get("batch_id") or resp.get("id")
                except Exception:
                    batch_id = None
            ready, failed = _scan_and_prepare_folder(folder, cache_dir)
            return batch_id, ready, failed

        self.runner.run(
            fn=run_import,
            on_success=lambda res: self._on_import_finished(folder, res),
            on_error=self._on_error,
        )

    def _on_import_finished(
        self,
        folder: str,
        res: tuple[Optional[str], list[IntakeItem], list[IntakeItem]],
    ) -> None:
        self.import_folder_btn.setEnabled(True)
        batch_id, ready, failed = res
        if batch_id:
            self.active_batch_id = str(batch_id)
            self.kpi_batch_label.setText(f"Active Batch: {self.active_batch_id}")
            self.batch_status_label.setText(f"Batch: {self.active_batch_id} | Source: {folder}")
        else:
            self.batch_status_label.setText(f"Local Intake | Source: {folder}")

        self.intake_items.extend(ready)
        self.failed_items.extend(failed)

        self._rebuild_thumb_grid()
        self._rebuild_failed_list()
        self._refresh_counters()

        msg = (
            f"Imported from '{folder}': {len(ready)} readable file(s), "
            f"{len(failed)} quarantined to Failed Intake (originals untouched)."
        )
        self.activity_log.append(msg)
        self.statusBar().showMessage(msg)

    def _classify_selected(self, category: str) -> None:
        if not self.pages["Classification"].isVisible():
            return
        selected_items = self.thumb_grid.selectedItems()
        if not selected_items:
            return
        ids = {lw_item.data(Qt.UserRole) for lw_item in selected_items}
        count = 0
        for item in self.intake_items:
            if item.item_id in ids:
                item.category = category
                count += 1
        self._rebuild_thumb_grid()
        self._refresh_counters()
        self.statusBar().showMessage(f"Assigned {count} item(s) to '{category}'")

    def on_flag_selected_failed(self) -> None:
        selected_items = self.thumb_grid.selectedItems()
        if not selected_items:
            return
        ids = {lw_item.data(Qt.UserRole) for lw_item in selected_items}
        kept: list[IntakeItem] = []
        moved = 0
        for item in self.intake_items:
            if item.item_id in ids:
                item.status = "failed"
                item.reason = "Flagged manually during classification"
                self.failed_items.append(item)
                moved += 1
            else:
                kept.append(item)
        self.intake_items = kept
        self._rebuild_thumb_grid()
        self._rebuild_failed_list()
        self._refresh_counters()
        self.statusBar().showMessage(f"Moved {moved} item(s) to Failed Intake")

    def on_requeue_failed(self) -> None:
        selected = self.failed_list.selectedItems()
        if not selected:
            return
        ids = {lw_item.data(Qt.UserRole) for lw_item in selected}
        still_failed: list[IntakeItem] = []
        restored = 0
        for item in self.failed_items:
            if item.item_id in ids and item.ext in IMAGE_EXTS and item.size_bytes > 0:
                item.status = "ready"
                item.reason = ""
                item.category = "Unclassified"
                self.intake_items.append(item)
                restored += 1
            else:
                still_failed.append(item)
        self.failed_items = still_failed
        self._rebuild_thumb_grid()
        self._rebuild_failed_list()
        self._refresh_counters()
        self.statusBar().showMessage(f"Returned {restored} valid item(s) to Unclassified queue")

    def on_run_ai_classification(self) -> None:
        targets = self.thumb_grid.selectedItems()
        selected_ids = {lw.data(Qt.UserRole) for lw in targets} if targets else None
        items_to_run = [
            it for it in self.intake_items
            if (selected_ids is None and it.category == "Unclassified")
            or (selected_ids is not None and it.item_id in selected_ids)
        ]
        if not items_to_run:
            QMessageBox.information(self, "Nothing to Classify", "Select items or import unclassified items first.")
            return

        self.btn_ai_classify.setEnabled(False)
        self.statusBar().showMessage(f"Running 4-Task AI on {len(items_to_run)} item(s)...")

        def work() -> list[AIClassificationResult]:
            return [
                classify_item_4_tasks(it.item_id, it.source_path, it.filename, use_ocr=True)
                for it in items_to_run
            ]

        self.runner.run(
            fn=work,
            on_success=self._on_ai_classification_done,
            on_error=self._on_error,
        )

    def _on_ai_classification_done(self, results: list[AIClassificationResult]) -> None:
        self.btn_ai_classify.setEnabled(True)
        by_id = {r.item_id: r for r in results}
        updated = 0
        for it in self.intake_items:
            r = by_id.get(it.item_id)
            if r:
                it.category = r.suggested_category
                it.meta["ai_role"] = r.suggested_role
                it.meta["ai_digits"] = r.extracted_digits
                it.meta["ai_note"] = r.note
                updated += 1

        self._rebuild_thumb_grid()
        self._refresh_counters()
        msg = f"4-Task AI suggested categories for {updated} item(s) — review and adjust if needed."
        self.activity_log.append(msg)
        self.statusBar().showMessage(msg)

    def on_ai_read_and_suggest_pairs(self) -> None:
        self._sync_pair_area_prefix_default()
        prefix = self.locked_prefix_edit.text().strip() or "ADG"
        used_ids = self._assigned_child_photo_ids()
        candidates = [
            it for it in self.intake_items
            if it.category == "Child Photos" and it.item_id not in used_ids
        ]
        if not candidates:
            QMessageBox.information(self, "No Child Photos", "Classify items as 'Child Photos' first.")
            return

        self.ai_pair_btn.setEnabled(False)
        self.statusBar().showMessage(f"Reading codes & comparing {len(candidates)} Child Photos...")

        def work() -> list[AIClassificationResult]:
            return [
                classify_item_4_tasks(it.item_id, it.source_path, it.filename, use_ocr=True)
                for it in candidates
            ]

        self.runner.run(
            fn=work,
            on_success=lambda res: self._on_ai_pair_suggestions_ready(prefix, candidates, res),
            on_error=self._on_error,
        )

    def _on_ai_pair_suggestions_ready(
        self,
        prefix: str,
        candidates: list[IntakeItem],
        results: list[AIClassificationResult],
    ) -> None:
        self.ai_pair_btn.setEnabled(True)
        res_map = {r.item_id: r for r in results}
        for it in candidates:
            r = res_map.get(it.item_id)
            if r:
                it.meta["ai_role"] = r.suggested_role
                it.meta["ai_digits"] = r.extracted_digits
                it.meta["ai_note"] = r.note

        groups: dict[str, list[IntakeItem]] = {}
        order: list[str] = []
        for it in candidates:
            digits = str(it.meta.get("ai_digits") or "")
            key = f"id:{digits}" if digits else f"stem:{_stem_key(it.filename) or it.item_id}"
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(it)

        created = 0
        for key in order:
            grp = groups[key]
            code_item: Optional[IntakeItem] = None
            portrait_item: Optional[IntakeItem] = None
            suggested_digits = ""

            for it in grp:
                d = str(it.meta.get("ai_digits") or "")
                role = str(it.meta.get("ai_role") or "")
                if d and not suggested_digits:
                    suggested_digits = d
                if role == "code" and code_item is None:
                    code_item = it
                elif role == "portrait" and portrait_item is None:
                    portrait_item = it

            for it in grp:
                if it.item_id not in {
                    code_item.item_id if code_item else "",
                    portrait_item.item_id if portrait_item else "",
                }:
                    if code_item is None:
                        code_item = it
                    elif portrait_item is None:
                        portrait_item = it

            # Only digits actually read from the code photo; never an invented number.
            digits_to_use = suggested_digits
            rec = PairedChildRecord(
                pair_id=str(uuid.uuid4()),
                area_prefix=prefix,
                child_number=digits_to_use,
                code_item_id=code_item.item_id if code_item else None,
                portrait_item_id=portrait_item.item_id if portrait_item else None,
                confirmed=False,
                suggested=True,
            )
            self.paired_records.append(rec)
            created += 1

        if self.current_pair_index < 0 and self.paired_records:
            self.current_pair_index = 0

        self._refresh_pair_pool()
        self._refresh_pair_ui()
        msg = f"AI suggested {created} pair(s) with code/role hints — verify and press Enter to confirm."
        self.activity_log.append(msg)
        self.statusBar().showMessage(msg)

    def _rebuild_thumb_grid(self) -> None:
        self.thumb_grid.clear()
        query = self.search_edit.text().strip().lower()
        cat_filter = self.category_filter_combo.currentText()

        for item in self.intake_items:
            if query and query not in item.filename.lower():
                continue
            if cat_filter != "All" and item.category != cat_filter:
                continue

            tag = "[DUP] " if item.status == "duplicate" else ""
            label = f"{tag}{item.filename}\n[{item.category}]"
            lw_item = QListWidgetItem(label)
            lw_item.setData(Qt.UserRole, item.item_id)
            lw_item.setToolTip(
                f"File: {item.source_path}\nCategory: {item.category}\n"
                f"Size: {item.size_bytes} bytes | SHA-256: {item.sha256[:16]}..."
            )
            if item.thumb_path and Path(item.thumb_path).exists():
                lw_item.setIcon(QIcon(item.thumb_path))
            self.thumb_grid.addItem(lw_item)

    def _rebuild_failed_list(self) -> None:
        self.failed_list.clear()
        for item in self.failed_items:
            lw = QListWidgetItem(f"{item.filename} — {item.reason} ({item.source_path})")
            lw.setData(Qt.UserRole, item.item_id)
            self.failed_list.addItem(lw)

    # ---------------- Stage 3 & 4: Pairing & ID Logic ----------------

    def _sync_pair_area_prefix_default(self) -> None:
        prefix = self.import_area_edit.text().strip().upper() or self.default_area_edit.text().strip().upper() or "ADG"
        self.locked_prefix_edit.setText(prefix)

    def _assigned_child_photo_ids(self) -> set[str]:
        used: set[str] = set()
        for rec in self.paired_records:
            if rec.code_item_id:
                used.add(rec.code_item_id)
            if rec.portrait_item_id:
                used.add(rec.portrait_item_id)
        return used

    def on_suggest_pairs(self) -> None:
        self._sync_pair_area_prefix_default()
        prefix = self.locked_prefix_edit.text().strip() or "ADG"
        used_ids = self._assigned_child_photo_ids()

        candidates = [
            it for it in self.intake_items
            if it.category == "Child Photos" and it.item_id not in used_ids
        ]
        if not candidates:
            self._refresh_pair_pool()
            self._refresh_pair_ui()
            self.statusBar().showMessage("No unassigned Child Photos available to suggest pairs")
            return

        by_key: dict[str, list[IntakeItem]] = {}
        order_keys: list[str] = []
        for it in candidates:
            k = _stem_key(it.filename) or it.item_id
            if k not in by_key:
                by_key[k] = []
                order_keys.append(k)
            by_key[k].append(it)

        created_count = 0
        for k in order_keys:
            group = by_key[k]
            code_item: Optional[IntakeItem] = None
            portrait_item: Optional[IntakeItem] = None
            leftovers: list[IntakeItem] = []

            for it in group:
                low = it.filename.lower()
                if "code" in low and code_item is None:
                    code_item = it
                elif "portrait" in low and portrait_item is None:
                    portrait_item = it
                else:
                    leftovers.append(it)

            for it in leftovers:
                if code_item is None:
                    code_item = it
                elif portrait_item is None:
                    portrait_item = it

            rec = PairedChildRecord(
                pair_id=str(uuid.uuid4()),
                area_prefix=prefix,
                child_number="",
                code_item_id=code_item.item_id if code_item else None,
                portrait_item_id=portrait_item.item_id if portrait_item else None,
                confirmed=False,
                suggested=True,
            )
            self.paired_records.append(rec)
            created_count += 1

        if self.current_pair_index < 0 and self.paired_records:
            self.current_pair_index = 0

        self._refresh_pair_pool()
        self._refresh_pair_ui()
        self.statusBar().showMessage(f"Suggested {created_count} pair record(s) — confirm each pair")

    def on_new_pair_record(self) -> None:
        self._sync_pair_area_prefix_default()
        prefix = self.locked_prefix_edit.text().strip() or "ADG"
        rec = PairedChildRecord(
            pair_id=str(uuid.uuid4()),
            area_prefix=prefix,
            child_number="",
            confirmed=False,
            suggested=False,
        )
        self.paired_records.append(rec)
        self.current_pair_index = len(self.paired_records) - 1
        self._refresh_pair_pool()
        self._refresh_pair_ui()
        self.child_digits_edit.setFocus()

    def on_select_pair_row(self, row: int) -> None:
        if 0 <= row < len(self.paired_records):
            self.current_pair_index = row
            self._refresh_pair_ui()

    def on_assign_pool_to_slot(self, slot: str) -> None:
        rec = self._current_pair()
        if not rec:
            self.on_new_pair_record()
            rec = self._current_pair()
            if not rec:
                return
        sel = self.child_photo_pool.currentItem()
        if not sel:
            QMessageBox.information(self, "Select Photo", "Pick a photo from the Child Photos pool first.")
            return
        item_id = sel.data(Qt.UserRole)
        if slot == "code":
            if rec.portrait_item_id == item_id:
                rec.portrait_item_id = None
            rec.code_item_id = item_id
        else:
            if rec.code_item_id == item_id:
                rec.code_item_id = None
            rec.portrait_item_id = item_id
        rec.confirmed = False
        self._refresh_pair_pool()
        self._refresh_pair_ui()

    def on_open_full_inspector(self) -> None:
        rec = self._current_pair()
        if not rec:
            QMessageBox.information(self, "No Active Pair", "Select or create a pair record first.")
            return
        dlg = FullResPairInspectorDialog(
            parent=self,
            child_id_label=rec.child_id or f"{rec.area_prefix}<?>",
            code_item=self._find_item(rec.code_item_id),
            portrait_item=self._find_item(rec.portrait_item_id),
        )
        dlg.exec()

    def on_use_filename_digits(self) -> None:
        rec = self._current_pair()
        if not rec:
            return
        code_item = self._find_item(rec.code_item_id)
        portrait_item = self._find_item(rec.portrait_item_id)
        for cand in (code_item, portrait_item):
            if cand:
                m = re.search(r"(\d+)", Path(cand.filename).stem)
                if m:
                    digits = str(int(m.group(1)))
                    self.child_digits_edit.setText(digits)
                    self.statusBar().showMessage(f"Extracted digits '{digits}' from {cand.filename}")
                    return
        QMessageBox.information(self, "No Digits Found", "No digits were found in the assigned filenames.")

    def on_swap_slots(self) -> None:
        rec = self._current_pair()
        if not rec:
            return
        rec.code_item_id, rec.portrait_item_id = rec.portrait_item_id, rec.code_item_id
        rec.confirmed = False
        self._refresh_pair_ui()

    def on_clear_slots(self) -> None:
        rec = self._current_pair()
        if not rec:
            return
        rec.code_item_id = None
        rec.portrait_item_id = None
        rec.confirmed = False
        self._refresh_pair_pool()
        self._refresh_pair_ui()

    def _on_zoom_changed(self, value: int) -> None:
        self.slot1_preview.setMinimumSize(value, value)
        self.slot2_preview.setMinimumSize(value, value)
        self._refresh_pair_ui()

    def on_digits_changed(self, text: str) -> None:
        digits_only = re.sub(r"\D", "", text)
        if digits_only != text:
            self.child_digits_edit.setText(digits_only)
            return
        rec = self._current_pair()
        if rec:
            rec.child_number = digits_only
            rec.confirmed = False
            self._update_pair_validation_ui(rec)
            self._refresh_pair_queue_labels(select_current=False)

    def _validate_pair(self, rec: PairedChildRecord) -> tuple[bool, str]:
        digits = re.sub(r"\D", "", rec.child_number)
        if not digits:
            return False, "Enter numeric digits only for Child ID."
        candidate_id = f"{rec.area_prefix}{digits}"
        for other in self.paired_records:
            if other.pair_id != rec.pair_id and other.child_id == candidate_id:
                return False, f"Duplicate Child ID '{candidate_id}' already used in this batch."
        if not rec.code_item_id or not rec.portrait_item_id:
            return False, "Both Slot 1 (CODE) and Slot 2 (PORTRAIT) photos are required."
        return True, f"Valid record ready: {candidate_id} (CODE + PORTRAIT paired)."

    def _update_pair_validation_ui(self, rec: Optional[PairedChildRecord]) -> None:
        if not rec:
            self.preview_child_id_label.setText("Child ID: —")
            self.pair_validation_label.setText("Select or suggest a pair to begin.")
            return
        digits = re.sub(r"\D", "", rec.child_number)
        self.preview_child_id_label.setText(f"Child ID: {rec.area_prefix}{digits}" if digits else "Child ID: —")
        ok, msg = self._validate_pair(rec)
        prefix_state = "CONFIRMED" if rec.confirmed else ("SUGGESTED" if rec.suggested else "DRAFT")
        self.pair_validation_label.setText(f"[{prefix_state}] {msg}")

    def on_confirm_pair_and_next(self) -> None:
        rec = self._current_pair()
        if not rec:
            return
        digits = re.sub(r"\D", "", self.child_digits_edit.text())
        rec.child_number = digits
        ok, msg = self._validate_pair(rec)
        if not ok:
            QMessageBox.warning(self, "Cannot Confirm Pair", msg)
            return
        if self.session is None:
            QMessageBox.warning(
                self,
                "Sign In Required",
                "Sign in first, so the Child ID can be checked against the registry.",
            )
            return

        child_id = rec.child_id
        pair_id = rec.pair_id
        self.confirm_pair_btn.setEnabled(False)
        self.statusBar().showMessage(f"Checking {child_id} in the registry...")
        self.runner.run(
            fn=lambda: self.client.lookup_child(child_id),
            on_success=lambda found: self._on_child_lookup_done(pair_id, child_id, found),
            on_error=self._on_child_lookup_failed,
        )

    def _on_child_lookup_failed(self, exc: Exception) -> None:
        self.confirm_pair_btn.setEnabled(True)
        self._on_error(exc)

    def _on_child_lookup_done(self, pair_id: str, child_id: str, found: Optional[dict[str, Any]]) -> None:
        self.confirm_pair_btn.setEnabled(True)
        rec = next((r for r in self.paired_records if r.pair_id == pair_id), None)
        if rec is None or rec.child_id != child_id:
            # The pair was edited or removed while the lookup ran; let the user confirm again.
            return
        if not found:
            QMessageBox.warning(
                self,
                "Unknown Child ID",
                f"{child_id} is not in the registry for your regions.\n\n"
                "Check the digits against the code photo. A new child has to be "
                "registered before their photos can be confirmed.",
            )
            self.statusBar().showMessage(f"{child_id} not found in the registry")
            return
        rec.child_name = str(found.get("full_name") or "")
        self._mark_pair_confirmed(rec)

    def _mark_pair_confirmed(self, rec: PairedChildRecord) -> None:
        rec.confirmed = True
        self._refresh_pair_queue_labels(select_current=False)
        self._refresh_counters()
        name = f" ({rec.child_name})" if rec.child_name else ""
        self.statusBar().showMessage(f"Confirmed {rec.child_id}{name}")

        for offset in range(1, len(self.paired_records) + 1):
            idx = (self.current_pair_index + offset) % len(self.paired_records)
            if not self.paired_records[idx].confirmed:
                self.current_pair_index = idx
                self._refresh_pair_ui()
                self.child_digits_edit.setFocus()
                self.child_digits_edit.selectAll()
                return

        self._update_pair_validation_ui(rec)

    def _render_slot_image(
        self, label_widget: QLabel, file_label: QLabel, item: Optional[IntakeItem], empty_text: str
    ) -> None:
        if not item:
            label_widget.setPixmap(QPixmap())
            label_widget.setText(empty_text)
            file_label.setText("File: None")
            return
        # Always render from full-resolution source image for clear code reading
        img_source = item.source_path if Path(item.source_path).exists() else item.thumb_path
        pm = QPixmap(img_source)
        if pm.isNull():
            label_widget.setPixmap(QPixmap())
            label_widget.setText(f"Preview unavailable:\n{item.filename}")
            file_label.setText(f"File: {item.filename} (Unreadable)")
            return
        file_label.setText(f"File: {item.filename} ({pm.width()}x{pm.height()} px)")
        target_size = label_widget.size() - QSize(12, 12)
        if target_size.width() > 20 and target_size.height() > 20:
            pm = pm.scaled(target_size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        label_widget.setPixmap(pm)

    def _refresh_pair_pool(self) -> None:
        self.child_photo_pool.clear()
        used = self._assigned_child_photo_ids()
        for it in self.intake_items:
            if it.category == "Child Photos" and it.item_id not in used:
                lw = QListWidgetItem(it.filename)
                lw.setData(Qt.UserRole, it.item_id)
                if it.thumb_path and Path(it.thumb_path).exists():
                    lw.setIcon(QIcon(it.thumb_path))
                self.child_photo_pool.addItem(lw)

    def _refresh_pair_queue_labels(self, select_current: bool = True) -> None:
        self.pair_queue_list.blockSignals(True)
        self.pair_queue_list.clear()
        for rec in self.paired_records:
            cid = rec.child_id or f"{rec.area_prefix}<?>"
            mark = "[OK]" if rec.confirmed else ("[SUG]" if rec.suggested else "[...]")
            has_c = "C" if rec.code_item_id else "-"
            has_p = "P" if rec.portrait_item_id else "-"
            lw = QListWidgetItem(f"{mark} {cid}  ({has_c}/{has_p})")
            self.pair_queue_list.addItem(lw)
        if select_current and 0 <= self.current_pair_index < len(self.paired_records):
            self.pair_queue_list.setCurrentRow(self.current_pair_index)
        self.pair_queue_list.blockSignals(False)

    def _refresh_pair_ui(self) -> None:
        self._refresh_pair_queue_labels(select_current=True)
        rec = self._current_pair()
        if not rec:
            self.locked_prefix_edit.setText(self.import_area_edit.text().strip().upper() or "ADG")
            self.child_digits_edit.clear()
            self._render_slot_image(self.slot1_preview, self.slot1_file_label, None, "No CODE photo")
            self._render_slot_image(self.slot2_preview, self.slot2_file_label, None, "No PORTRAIT photo")
            self._update_pair_validation_ui(None)
            return

        self.locked_prefix_edit.setText(rec.area_prefix)
        self.child_digits_edit.blockSignals(True)
        self.child_digits_edit.setText(rec.child_number)
        self.child_digits_edit.blockSignals(False)

        self._render_slot_image(
            self.slot1_preview,
            self.slot1_file_label,
            self._find_item(rec.code_item_id),
            "No CODE photo",
        )
        self._render_slot_image(
            self.slot2_preview,
            self.slot2_file_label,
            self._find_item(rec.portrait_item_id),
            "No PORTRAIT photo",
        )
        self._update_pair_validation_ui(rec)

    def _refresh_counters(self) -> None:
        self._save_draft()  # every change to the intake ends here, so this is the autosave point
        total = len(self.intake_items)
        counts = {c: 0 for c in CATEGORIES}
        classified = 0
        for it in self.intake_items:
            counts[it.category] = counts.get(it.category, 0) + 1
            if it.category != "Unclassified":
                classified += 1

        confirmed_pairs = sum(1 for r in self.paired_records if r.confirmed)
        self.counters_label.setText(
            f"Total: {total} | Unclassified: {counts['Unclassified']} | "
            f"Child Photos: {counts['Child Photos']} | Application Forms: {counts['Application Forms']} | "
            f"Account Books: {counts['Account Books']} | Education Information: {counts['Education Information']} | "
            f"Confirmed Pairs: {confirmed_pairs}/{len(self.paired_records)} | Failed: {len(self.failed_items)}"
        )
        self.kpi_imported_label.setText(
            f"Imported / Classified: {total} / {classified} | Pairs: {confirmed_pairs}"
        )
        self.kpi_failed_label.setText(f"Failed Intake Items: {len(self.failed_items)}")

    # ---------------- Session, Health & Excel Handlers ----------------

    def _on_error(self, exc: Exception) -> None:
        self.login_btn.setEnabled(True)
        self.refresh_health_btn.setEnabled(True)
        self.import_folder_btn.setEnabled(True)
        if hasattr(self, "btn_ai_classify"):
            self.btn_ai_classify.setEnabled(True)
        if hasattr(self, "ai_pair_btn"):
            self.ai_pair_btn.setEnabled(True)
        detail = exc.detail if isinstance(exc, CRMSApiError) else str(exc)
        self.statusBar().showMessage(f"Error: {detail}")
        QMessageBox.critical(self, "CRMS Error", str(detail))

    def on_login(self) -> None:
        username = self.username_edit.text().strip()
        password = self.password_edit.text()
        if not username or not password:
            QMessageBox.warning(self, "Missing Input", "Enter username and password.")
            return

        self.login_btn.setEnabled(False)
        self.statusBar().showMessage("Signing in...")
        self.runner.run(
            fn=lambda: self.client.login(username, password),
            on_success=self._on_login_ok,
            on_error=self._on_error,
        )

    def _on_login_ok(self, info: SessionInfo) -> None:
        if info.must_change_password:
            self._force_password_change(info)
            return
        self.session = info
        self.login_btn.setEnabled(True)
        self.logout_btn.setEnabled(True)
        self._set_workspace_enabled(True)
        cluster = info.assigned_cluster or "none"
        self.session_label.setText(f"{info.full_name} ({info.role}) | Cluster: {cluster}")
        self.activity_log.append(f"Signed in as {info.username} (role={info.role}, cluster={cluster}).")
        self.on_check_health()

    def _force_password_change(self, info: SessionInfo) -> None:
        """The account has a temporary password: set a new one before working."""
        self.login_btn.setEnabled(True)
        current = self.password_edit.text()
        new_pw, ok = QInputDialog.getText(
            self,
            "Change Password",
            "Your password must be changed before you continue.\nNew password (at least 10 characters):",
            QLineEdit.Password,
        )
        again = ""
        if ok and new_pw:
            again, ok = QInputDialog.getText(
                self, "Change Password", "Type the new password again:", QLineEdit.Password
            )
        if not ok or not new_pw:
            self.statusBar().showMessage("Password not changed; signing out")
            self.on_logout()
            return
        if new_pw != again:
            QMessageBox.warning(self, "Change Password", "The two passwords don't match. Sign in and try again.")
            self.on_logout()
            return

        def done(_: Any) -> None:
            self.password_edit.clear()
            info.must_change_password = False
            self.activity_log.append("Password changed.")
            self._on_login_ok(info)

        def failed(exc: Exception) -> None:
            self._on_error(exc)
            self.on_logout()

        self.runner.run(fn=lambda: self.client.change_password(current, new_pw), on_success=done, on_error=failed)

    def on_logout(self) -> None:
        self.runner.run(
            fn=self.client.logout,
            on_success=lambda _: self._on_logout_ok(),
            on_error=self._on_error,
        )

    def _on_logout_ok(self) -> None:
        self.session = None
        self.login_btn.setEnabled(True)
        self.logout_btn.setEnabled(False)
        self._set_workspace_enabled(False)
        self.session_label.setText("Signed out")
        self.statusBar().showMessage("Signed out")

    def on_check_health(self) -> None:
        self.refresh_health_btn.setEnabled(False)
        self.runner.run(
            fn=self.client.health,
            on_success=self._on_health_ok,
            on_error=self._on_error,
        )

    def _on_health_ok(self, data: dict[str, Any]) -> None:
        self.refresh_health_btn.setEnabled(True)
        status = data.get("status", "ok")
        self.kpi_backend_label.setText(f"Backend: {status.upper()}")
        self.statusBar().showMessage(f"Backend health: {status}")

    def on_browse_legacy_excel(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Legacy Excel Workbook (≤ 2026)",
            str(Path.home()),
            "Excel Files (*.xlsx *.xls);;All Files (*.*)",
        )
        if path:
            self.legacy_excel_edit.setText(path)

    def on_stage_legacy_excel(self) -> None:
        workbook = self.legacy_excel_edit.text().strip()
        if not workbook:
            QMessageBox.warning(self, "No File", "Choose a legacy Excel file (up to 2026) first.")
            return
        self.activity_log.append(
            f"Queued legacy Excel backfill check for: {workbook} (records with year <= 2026)."
        )
        self.statusBar().showMessage("Legacy Excel workbook selected for migration review")

    def on_export_yearly_report(self) -> None:
        year = int(self.report_year_spin.value())
        save_path, _ = QFileDialog.getSaveFileName(
            self,
            f"Save {year} CRMS Excel Report",
            str(Path.home() / f"CRMS_Report_{year}.xlsx"),
            "Excel Workbook (*.xlsx)",
        )
        if save_path:
            self.activity_log.append(f"Scheduled yearly Excel report export for {year} -> {save_path}.")
            self.statusBar().showMessage(f"Yearly report target set for {year}")

    def on_apply_settings(self) -> None:
        new_url = self.api_url_edit.text().strip()
        if not new_url:
            QMessageBox.warning(self, "Invalid URL", "FastAPI Base URL cannot be empty.")
            return
        was_logged_in = self.session is not None
        self.client.close()
        self.client = CRMSServiceClient(base_url=new_url)
        self.session = None
        self.logout_btn.setEnabled(False)
        if was_logged_in:
            self._set_workspace_enabled(False)
            self.session_label.setText("Signed out (URL changed — please sign in again)")
        self.statusBar().showMessage(f"Updated API URL to {new_url}")

    def closeEvent(self, event) -> None:  # noqa: N802
        try:
            self.client.logout()
        except Exception:  # noqa: BLE001
            pass
        self.client.close()
        super().closeEvent(event)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    win = CRMSIntakeStationWindow()
    win.show()
    sys.exit(app.exec())
