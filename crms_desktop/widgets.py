"""Reusable widgets: clickable preview and the full-resolution pair inspector."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from intake_sync import IntakeItem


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

