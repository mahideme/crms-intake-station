"""Possible Duplicates screen (audit T3-8): pairs of similar children in one area; an admin merges."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class DuplicatesView:
    def _build_duplicates_page(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        bar = QHBoxLayout()
        self.dup_area_edit = QLineEdit()
        self.dup_area_edit.setPlaceholderText("Area code")
        find = QPushButton("Find possible duplicates")
        find.clicked.connect(self.on_find_duplicates)
        for w in (QLabel("Area"), self.dup_area_edit, find):
            bar.addWidget(w)
        bar.addStretch(1)
        root.addLayout(bar)
        root.addWidget(QLabel("Look up both children before merging. The first ID is kept; the second is merged "
                              "into it (admin only, can't be undone here)."))
        self.dup_list = QListWidget()
        root.addWidget(self.dup_list, 1)
        merge = QHBoxLayout()
        self.dup_note_edit = QLineEdit()
        self.dup_note_edit.setPlaceholderText("Why they are the same child (required)")
        self.dup_merge_btn = QPushButton("Merge second into first")
        self.dup_merge_btn.clicked.connect(self.on_merge_duplicate)
        swap = QPushButton("Swap (keep the other)")
        swap.clicked.connect(self.on_swap_duplicate)
        merge.addWidget(self.dup_note_edit, 1)
        merge.addWidget(swap)
        merge.addWidget(self.dup_merge_btn)
        root.addLayout(merge)
        return page

    def on_find_duplicates(self) -> None:
        area = self.dup_area_edit.text().strip().upper()
        if not area:
            QMessageBox.warning(self, "Missing area", "Enter an area code.")
            return
        self.runner.run(fn=lambda: self.client.possible_duplicates(area),
                        on_success=self._on_duplicates, on_error=self._on_error)

    def _on_duplicates(self, pairs: list) -> None:
        self.dup_list.clear()
        for p in pairs:
            item = QListWidgetItem(f"{p['a']} {p['a_name']}   =?   {p['b']} {p['b_name']}   "
                                   f"(born {p['birth_date'] or '?'}, {int(p['score'] * 100)}% alike)")
            item.setData(Qt.UserRole, (p["a"], p["b"]))
            self.dup_list.addItem(item)
        self.statusBar().showMessage(f"{len(pairs)} possible duplicates")

    def on_swap_duplicate(self) -> None:
        item = self.dup_list.currentItem()
        if item:
            keep, dup = item.data(Qt.UserRole)
            item.setData(Qt.UserRole, (dup, keep))
            item.setText(f"keep {dup}, merge {keep} into it")

    def on_merge_duplicate(self) -> None:
        item = self.dup_list.currentItem()
        note = self.dup_note_edit.text().strip()
        if not item or len(note) < 5:
            QMessageBox.warning(self, "Missing details", "Choose a pair and say why they are the same child.")
            return
        keep, dup = item.data(Qt.UserRole)
        if QMessageBox.question(self, "Merge", f"Merge {dup} into {keep}? {dup} will point to {keep}.") \
                != QMessageBox.Yes:
            return
        self.runner.run(fn=lambda: self.client.merge_children(keep, dup, note),
                        on_success=lambda r: (self.dup_note_edit.clear(), self.on_find_duplicates(),
                                              self.statusBar().showMessage(f"Merged {r['merged']} into {r['kept']}")),
                        on_error=self._on_error)
