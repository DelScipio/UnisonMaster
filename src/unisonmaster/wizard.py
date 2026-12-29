"""Wizard dialog that builds Unison ignore patterns."""

import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QMessageBox, QPlainTextEdit,
    QPushButton, QRadioButton, QVBoxLayout,
)

from .gitignore_db import GitignoreDB, convert
from .style import fit_height
from .unison_cmd import escape_pattern


class IgnorePacksDialog(QDialog):
    """Browse github/gitignore templates and preview them as Unison patterns."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Ignore packs (github/gitignore)")
        self.resize(680, 440)
        self._names: list[str] = []
        self._patterns: list[str] = []
        self._current = ""

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Type to search — python, node, rust…")
        self.search_edit.textChanged.connect(self._filter)

        self.template_list = QListWidget()
        self.template_list.currentTextChanged.connect(self._select)

        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setPlaceholderText("Select a template to preview its patterns")

        self.status_label = QLabel("Loading template catalog…")
        self.status_label.setObjectName("subtle")
        self.status_label.setWordWrap(True)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.insert_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.insert_btn.setText("Insert")
        self.insert_btn.setEnabled(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        panes = QHBoxLayout()
        panes.addWidget(self.template_list, stretch=2)
        panes.addWidget(self.preview, stretch=3)

        layout = QVBoxLayout(self)
        layout.addWidget(self.search_edit)
        layout.addLayout(panes, stretch=1)
        layout.addWidget(self.status_label)
        caution = QLabel(
            "⚠ These lists are written for Git, not for backups: many also skip .env "
            "files, databases, logs, or folders named build and lib. Remove what you "
            "want synced after inserting.")
        caution.setWordWrap(True)
        layout.addWidget(caution)
        layout.addWidget(buttons)

        self.db = GitignoreDB(self)
        self.db.index_ready.connect(self._on_index)
        self.db.index_error.connect(self.status_label.setText)
        self.db.template_ready.connect(self._on_template)
        self.db.template_error.connect(lambda _n, msg: self.status_label.setText(msg))
        self.db.fetch_index()

    def patterns(self) -> list[str]:
        return list(self._patterns)

    def _on_index(self, names: list[str]):
        self._names = names
        self.status_label.setText(f"{len(names)} templates available.")
        self._filter(self.search_edit.text())

    def _filter(self, text: str):
        needle = text.strip().lower()
        self.template_list.clear()
        self.template_list.addItems(
            [n for n in self._names if needle in n.lower()] if needle else self._names
        )

    def _select(self, name: str):
        self._patterns = []
        self.insert_btn.setEnabled(False)
        if not name:
            self.preview.clear()
            return
        self._current = name
        self.preview.setPlainText("Loading…")
        self.db.fetch_template(name)

    def _on_template(self, name: str, text: str):
        if name != self._current:
            return  # a newer selection superseded this fetch
        patterns, negations, unsupported = convert(text)
        self._patterns = patterns
        self.preview.setPlainText("\n".join(patterns))
        self.insert_btn.setEnabled(bool(patterns))
        parts = [f"{name}: {len(patterns)} patterns"]
        if negations:
            parts.append(f"{negations} negations (!) skipped")
        if unsupported:
            parts.append(f"{unsupported} unsupported skipped")
        self.status_label.setText(" · ".join(parts))


class IgnoreWizardDialog(QDialog):
    """Wizard that builds Unison ignore patterns: type + value,
    one-click presets and a staging list to insert several patterns at once."""

    TYPES = [
        ("Name", "File or folder with this name, anywhere in the tree",
         "Wildcards: * = any text, ? = one character, [abc] = a, b or c.  "
         "Examples: .git   *.tmp   cache?   backup[12]"),
        ("Extension", "Every file with this extension",
         "Type just the extension, without dot or asterisk.  Example: tmp → Name *.tmp"),
        ("Path", "A specific path, relative to the synced folder",
         "The * wildcard works per path segment.  Examples: node_modules   src/*/build   docs/draft.md"),
        ("Regex", "Regular expression matched against the full relative path",
         "Example: .*\\.(log|bak)$"),
    ]
    PREFIX = {0: "Name", 1: "Name", 2: "Path", 3: "Regex"}
    PRESETS = [
        (".git", "Name .git"), ("node_modules", "Name node_modules"),
        ("__pycache__", "Name __pycache__"), ("*.pyc", "Name *.pyc"),
        (".venv", "Name .venv"), ("*.tmp", "Name *.tmp"),
        ("*.log", "Name *.log"), (".DS_Store", "Name .DS_Store"),
        ("Thumbs.db", "Name Thumbs.db"), ("*~", "Name *~"),
    ]

    def __init__(self, parent=None, local_root: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Ignore pattern wizard")
        self.setMinimumWidth(620)
        self.local_root = local_root

        # --- pattern type (radios) ---
        self.type_group = QButtonGroup(self)
        radios_layout = QVBoxLayout()
        radios_layout.setSpacing(4)
        for i, (title, desc, _help) in enumerate(self.TYPES):
            radio = QRadioButton(f"{title} — {desc}")
            self.type_group.addButton(radio, i)
            radios_layout.addWidget(radio)
        self.type_group.button(0).setChecked(True)

        # --- value + pickers ---
        self.value_edit = QLineEdit()
        self.value_edit.setPlaceholderText("Type a value or use the buttons on the right")
        self.file_btn = QPushButton("File…")
        self.dir_btn = QPushButton("Folder…")
        self.file_btn.clicked.connect(lambda: self._browse(files=True))
        self.dir_btn.clicked.connect(lambda: self._browse(files=False))
        value_row = QHBoxLayout()
        value_row.addWidget(self.value_edit, stretch=1)
        value_row.addWidget(self.file_btn)
        value_row.addWidget(self.dir_btn)

        self.help_label = QLabel()
        self.help_label.setObjectName("subtle")
        self.help_label.setWordWrap(True)

        # --- live preview + add to list ---
        self.preview = QLabel("—")
        self.preview.setObjectName("preview")
        self.preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.add_btn = QPushButton("Add to list")
        self.add_btn.setObjectName("accent")
        self.add_btn.clicked.connect(self._add_current)
        preview_row = QHBoxLayout()
        preview_row.addWidget(self.preview, stretch=1)
        preview_row.addWidget(self.add_btn)

        # --- presets ---
        presets_label = QLabel("Common (one click to add):")
        presets_label.setObjectName("subtle")
        packs_btn = QPushButton("Packs…")
        packs_btn.setToolTip(
            "Add a whole pack from the github/gitignore template database "
            "(Python, Node, Rust, …), converted to Unison syntax"
        )
        packs_btn.clicked.connect(self._open_packs)
        presets_header = QHBoxLayout()
        presets_header.addWidget(presets_label)
        presets_header.addStretch()
        presets_header.addWidget(packs_btn)
        presets_rows = QVBoxLayout()
        presets_rows.setSpacing(6)
        per_row = 5
        for start in range(0, len(self.PRESETS), per_row):
            row = QHBoxLayout()
            row.setSpacing(6)
            for label, pattern in self.PRESETS[start:start + per_row]:
                chip = QPushButton(label)
                chip.setObjectName("chip")
                chip.setCursor(Qt.CursorShape.PointingHandCursor)
                chip.clicked.connect(lambda _=False, pat=pattern: self._add_pattern(pat))
                row.addWidget(chip)
            row.addStretch()
            presets_rows.addLayout(row)

        # --- staging list ---
        self.pattern_list = QListWidget()
        self.pattern_list.setFixedHeight(110)
        remove_btn = QPushButton("Remove selected")
        remove_btn.clicked.connect(self._remove_selected)
        list_header = QHBoxLayout()
        list_header.addWidget(QLabel("Patterns to insert:"))
        list_header.addStretch()
        list_header.addWidget(remove_btn)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Insert")
        buttons.accepted.connect(self._validate)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.addLayout(radios_layout)
        layout.addLayout(value_row)
        layout.addWidget(self.help_label)
        layout.addLayout(preview_row)
        layout.addLayout(presets_header)
        layout.addLayout(presets_rows)
        layout.addLayout(list_header)
        layout.addWidget(self.pattern_list)
        layout.addWidget(buttons)

        self.type_group.idToggled.connect(self._refresh)
        self.value_edit.textChanged.connect(self._refresh)
        self.value_edit.returnPressed.connect(self._add_current)
        self._refresh()

    # --- current pattern ---

    def showEvent(self, event):
        super().showEvent(event)
        fit_height(self)

    def _type_index(self) -> int:
        return self.type_group.checkedId()

    def pattern(self) -> str:
        value = self.value_edit.text().strip()
        if not value:
            return ""
        idx = self._type_index()
        if idx == 1:
            value = "*." + value.lstrip("*.")
        return f"{self.PREFIX[idx]} {value}"

    def _refresh(self, *_args):
        idx = self._type_index()
        self.help_label.setText(self.TYPES[idx][2])
        browsable = idx in (0, 2)
        self.file_btn.setVisible(browsable)
        self.dir_btn.setVisible(browsable)
        current = self.pattern()
        self.preview.setText(current or "—")
        self.add_btn.setEnabled(bool(current))

    def _browse(self, files: bool):
        start = self.local_root or str(Path.home())
        if files:
            path, _ = QFileDialog.getOpenFileName(self, "Choose file to ignore", start)
        else:
            path = QFileDialog.getExistingDirectory(self, "Choose folder to ignore", start)
        if not path:
            return
        if self._type_index() == 2 and self.local_root:
            rel = os.path.relpath(path, self.local_root)
            if rel == "." or rel.split(os.sep)[0] == "..":
                QMessageBox.warning(self, "Outside the folder",
                                    "Choose something inside the synced folder.")
                return
            self.value_edit.setText(escape_pattern(rel))
        else:
            self.value_edit.setText(escape_pattern(os.path.basename(path)))

    def _open_packs(self):
        dlg = IgnorePacksDialog(self)
        if dlg.exec():
            for pattern in dlg.patterns():
                self._add_pattern(pattern)

    # --- staging list ---

    def _add_pattern(self, pattern: str):
        if pattern and pattern not in self.patterns():
            self.pattern_list.addItem(pattern)

    def _add_current(self):
        if self.pattern():
            self._add_pattern(self.pattern())
            self.value_edit.clear()

    def _remove_selected(self):
        for item in self.pattern_list.selectedItems():
            self.pattern_list.takeItem(self.pattern_list.row(item))

    def patterns(self) -> list[str]:
        return [self.pattern_list.item(i).text() for i in range(self.pattern_list.count())]

    def _validate(self):
        # whatever is typed but not yet staged counts too
        self._add_current()
        if not self.patterns():
            QMessageBox.warning(self, "Nothing to insert",
                                "Add at least one pattern (or use the presets).")
            return
        self.accept()
