"""Import Excel screen (admins only): choose a workbook, see what it would change, then import it."""

from pathlib import Path

from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QLabel,
    QListWidget,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

KINDS = [("1. Area list", "areas"), ("2. Bank accounts", "accounts"), ("3. Child information", "children")]


class ImportsView:
    """Mixed into CRMSIntakeStationWindow; uses its widgets and client."""

    def _build_import_page(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        box = QGroupBox("Bring an Excel file into CRMS")
        form = QFormLayout(box)
        self.excel_kind = QComboBox()
        for text, kind in KINDS:
            self.excel_kind.addItem(text, kind)
        self.excel_year = QSpinBox()
        self.excel_year.setRange(2000, 2100)
        self.excel_year.setValue(self.active_year_spin.value())
        self.excel_choose_btn = QPushButton("Choose Excel file…")
        self.excel_import_btn = QPushButton("Import")
        self.excel_status = QLabel()
        self.excel_status.setWordWrap(True)
        form.addRow("What is in the file:", self.excel_kind)
        form.addRow("Year of the details:", self.excel_year)
        form.addRow("", self.excel_choose_btn)
        form.addRow("", self.excel_status)
        form.addRow("", self.excel_import_btn)
        root.addWidget(box)
        self.excel_list = QListWidget()
        root.addWidget(self.excel_list, 1)
        root.addWidget(QLabel("The first time, import the three kinds in this order: areas, bank accounts, children."))

        self.excel_kind.currentIndexChanged.connect(self._reset_import)
        self.excel_year.valueChanged.connect(self._reset_import)
        self.excel_choose_btn.clicked.connect(self.on_choose_excel)
        self.excel_import_btn.clicked.connect(self.on_import_excel)
        self._reset_import()
        return page

    def _reset_import(self) -> None:
        """Another kind, year or person: the file has to be checked again."""
        self._excel: tuple[str, bytes] | None = None
        self.excel_list.clear()
        self.excel_import_btn.setEnabled(False)
        self.excel_year.setEnabled(self.excel_kind.currentData() == "children")
        self.excel_status.setText("CRMS checks the file first and shows what it found. "
                                  "Nothing is saved until you press Import.")

    def on_choose_excel(self) -> None:
        name, _ = QFileDialog.getOpenFileName(self, "Choose Excel file", "", "Excel files (*.xlsx *.xlsm)")
        if not name:
            return
        self._reset_import()
        try:
            self._excel = (Path(name).name, Path(name).read_bytes())  # what was checked is what gets imported
        except OSError as exc:
            self._on_error(exc)
            return
        self._send_excel(save=False)

    def on_import_excel(self) -> None:
        self._send_excel(save=True)

    def _send_excel(self, save: bool) -> None:
        if self._excel is None:
            return
        (name, data), kind, year = self._excel, self.excel_kind.currentData(), self.excel_year.value()
        session = self.session
        self._set_import_busy(True)
        self.excel_status.setText(f"{'Importing' if save else 'Checking'} {name}… A big file can take a few minutes.")

        def done(result: dict) -> None:
            self._set_import_busy(False)
            if self.session is session:  # not someone who signed in meanwhile
                self._on_import_result(name, result)

        def failed(exc: Exception) -> None:
            self._set_import_busy(False)
            if self.session is session:
                self._reset_import()
                self._on_error(exc)

        self.runner.run(fn=lambda: self.client.import_excel(kind, name, data, year if kind == "children" else None,
                                                            save), on_success=done, on_error=failed)

    def _set_import_busy(self, busy: bool) -> None:
        self.excel_kind.setEnabled(not busy)
        self.excel_choose_btn.setEnabled(not busy)
        self.excel_year.setEnabled(not busy and self.excel_kind.currentData() == "children")
        self.excel_import_btn.setEnabled(False)

    def _on_import_result(self, name: str, result: dict) -> None:
        problems = result["problems"]
        self.excel_list.clear()
        self.excel_list.addItems([f"{c['what']}: {c['count']}" for c in result["counts"]])
        if problems:
            self.excel_list.addItems(["", f"{len(problems)} not saved, because something is wrong:", *problems])
        if result["notes"]:
            self.excel_list.addItems(["", "Good to know:", *result["notes"]])
        if result["saved"]:
            self._excel = None
            text = f"Done: {name} is in CRMS."
            self.activity_log.append(text)
        else:
            text = f"{name} is checked. This is what will happen if you press Import."
            if problems:
                text += (" Rows with something wrong are left out. You can correct them in Excel and choose the file "
                         "again, now or later.")
            self.excel_import_btn.setEnabled(True)
        self.excel_status.setText(text)
