"""Main window: toolbar, folder-pair list, and log console."""

from collections import deque
from datetime import datetime
from html import escape

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit,
    QProgressBar, QPushButton, QScrollArea, QSplitter, QVBoxLayout, QWidget,
)

from .config import (
    load_profiles, load_settings, save_profiles, save_settings, skipped_profiles,
)
from .dialogs import ProfileDialog, SettingsDialog
from .profile_row import ProfileRow

PROGRESS_CYCLE_MS = 4000  # how often the status bar rotates between active syncs

# log line coloring: a keyword colors a line only as a standalone token
# (after stripping surrounding punctuation), so path tokens like "error.log"
# are not miscolored. Success phrases stay substring matches (multi-word).
_ERROR_WORDS = frozenset({"error", "fatal", "failed", "refused"})
_WARN_WORDS = frozenset({"warning", "interrupted", "skipped", "retrying"})
_SUCCESS_SNIPPETS = ("(code 0)", "synchronization complete",
                     "nothing to do", "removed from known_hosts")
_TOKEN_STRIP = ":.,;!()[]"


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("UnisonMaster")
        self.resize(900, 560)
        self.setMinimumSize(640, 420)
        self.profiles = load_profiles()
        self.rows: list[ProfileRow] = []

        add_btn = QPushButton("Add folder")
        add_btn.setObjectName("accent")
        add_btn.clicked.connect(self.add_profile)
        add_btn.setShortcut("Ctrl+N")
        add_btn.setToolTip("Add a new local ⇄ remote folder pair (Ctrl+N)")

        settings_btn = QPushButton("Settings")
        settings_btn.clicked.connect(self.open_settings)
        settings_btn.setShortcut("Ctrl+,")
        settings_btn.setToolTip("Global transfer settings (applied on the next sync/watch) (Ctrl+,)")

        self.select_btn = QPushButton("Select all")
        self.select_btn.clicked.connect(self.toggle_select_all)
        self.select_btn.setToolTip("Select or deselect every folder pair")

        self.sync_batch_btn = QPushButton("Sync all")
        self.sync_batch_btn.clicked.connect(lambda: self._batch("sync"))
        self.sync_batch_btn.setShortcut("Ctrl+Shift+S")
        self.sync_batch_btn.setToolTip(
            "Sync the selected pairs, or all pairs if none are selected (Ctrl+Shift+S)")

        self.watch_batch_btn = QPushButton("Watch all")
        self.watch_batch_btn.clicked.connect(lambda: self._batch("watch"))
        self.watch_batch_btn.setToolTip("Watch the selected pairs, or all pairs if none are selected")

        stop_all_btn = QPushButton("Stop all")
        stop_all_btn.setObjectName("danger")
        stop_all_btn.clicked.connect(self.stop_all)
        stop_all_btn.setShortcut("Ctrl+.")
        stop_all_btn.setToolTip("Stop every running sync and watch (Ctrl+.)")

        QShortcut(QKeySequence("Ctrl+Q"), self, activated=self.close)

        toolbar = QHBoxLayout()
        toolbar.addWidget(add_btn)
        toolbar.addWidget(settings_btn)
        toolbar.addStretch()
        toolbar.addWidget(self.select_btn)
        toolbar.addWidget(self.sync_batch_btn)
        toolbar.addWidget(self.watch_batch_btn)
        toolbar.addWidget(stop_all_btn)

        self.rows_layout = QVBoxLayout()
        self.rows_layout.setSpacing(8)
        self.rows_layout.setContentsMargins(4, 4, 4, 4)
        self.rows_layout.addStretch()
        self.empty_panel = self._build_empty_panel()
        self.rows_layout.insertWidget(0, self.empty_panel, 1)
        rows_container = QWidget()
        rows_container.setLayout(self.rows_layout)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(rows_container)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        # every logged line kept as (html, plaintext) so the filter can rebuild
        # the view without re-running the syncs that produced it
        self._log_entries: deque[tuple[str, str]] = deque(maxlen=5000)

        log_title = QLabel("Log")
        log_title.setObjectName("subtle")
        self.log_filter = QLineEdit()
        self.log_filter.setPlaceholderText("Filter…")
        self.log_filter.setClearButtonEnabled(True)
        self.log_filter.setMaximumWidth(220)
        self.log_filter.textChanged.connect(self._apply_log_filter)
        clear_btn = QPushButton("Clear")
        clear_btn.setObjectName("chip")
        clear_btn.clicked.connect(self._clear_log)
        log_header = QHBoxLayout()
        log_header.setContentsMargins(4, 0, 4, 0)
        log_header.addWidget(log_title)
        log_header.addStretch()
        log_header.addWidget(self.log_filter)
        log_header.addWidget(clear_btn)
        log_panel = QWidget()
        log_layout = QVBoxLayout(log_panel)
        log_layout.setContentsMargins(0, 4, 0, 0)
        log_layout.setSpacing(4)
        log_layout.addLayout(log_header)
        log_layout.addWidget(self.log_view)

        top = QWidget()
        top_layout = QVBoxLayout(top)
        top_layout.addLayout(toolbar)
        top_layout.addWidget(scroll)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(top)
        splitter.addWidget(log_panel)
        splitter.setSizes([340, 180])
        self.setCentralWidget(splitter)

        # status bar: transfer progress, cycling between active syncs
        self._progress: dict[ProfileRow, tuple[int, str]] = {}
        self._cycle_idx = 0
        self.status_label = QLabel("Ready")
        self.status_label.setObjectName("subtle")
        self.global_progress = QProgressBar()
        self.global_progress.setRange(0, 100)
        self.global_progress.setFixedWidth(220)
        self.global_progress.hide()
        status = self.statusBar()
        status.setSizeGripEnabled(False)
        status.addWidget(self.status_label, 1)
        status.addPermanentWidget(self.global_progress)
        self._cycle_timer = QTimer(self)
        self._cycle_timer.setInterval(PROGRESS_CYCLE_MS)
        self._cycle_timer.timeout.connect(self._cycle_progress)

        for profile in self.profiles:
            self._add_row(profile)
        self.update_toolbar()

        skipped = skipped_profiles()
        if skipped:
            self.log(
                f"Skipped {skipped} invalid saved profile"
                f"{'s' if skipped != 1 else ''} in profiles.json."
            )

    def add_profile(self):
        dlg = ProfileDialog(self)
        if dlg.exec():
            profile = dlg.profile()
            self.profiles.append(profile)
            self.persist()
            self._add_row(profile)

    def open_settings(self):
        dlg = SettingsDialog(self, load_settings())
        if dlg.exec():
            save_settings(dlg.settings())
            self.log("Settings saved; they apply the next time a sync or watch starts.")

    def _build_empty_panel(self) -> QWidget:
        title = QLabel("No folders yet")
        title.setStyleSheet("font-size: 18px; font-weight: bold;")
        blurb = QLabel(
            "UnisonMaster keeps local folders in sync with a remote server "
            "over SSH, powered by Unison."
        )
        blurb.setObjectName("subtle")
        blurb.setWordWrap(True)
        glossary = QLabel(
            "<b>Sync</b> — one-shot two-way sync, right now<br>"
            "<b>Watch</b> — keep the pair continuously in sync<br>"
            "<b>Conflicts</b> — review files changed on both sides"
        )
        add_btn = QPushButton("Add folder")
        add_btn.setObjectName("accent")
        add_btn.clicked.connect(self.add_profile)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_row.addWidget(add_btn)
        btn_row.addStretch()

        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setSpacing(14)
        layout.addStretch()
        for w in (title, blurb, glossary):
            w.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(w)
        layout.addLayout(btn_row)
        layout.addStretch()
        return panel

    def _add_row(self, profile: dict):
        row = ProfileRow(self, profile)
        self.rows_layout.insertWidget(self.rows_layout.count() - 1, row)
        self.rows.append(row)
        row.select_box.toggled.connect(self.update_toolbar)
        self.update_toolbar()

    def remove_row(self, row: ProfileRow):
        self.report_progress(row, None, "")
        self.profiles.remove(row.profile)
        self.persist()
        self.rows.remove(row)
        self.rows_layout.removeWidget(row)
        row.deleteLater()
        self.update_toolbar()

    def selected_rows(self) -> list[ProfileRow]:
        return [r for r in self.rows if r.select_box.isChecked()]

    def update_toolbar(self, *_args):
        total = len(self.rows)
        self.empty_panel.setVisible(total == 0)
        n = len(self.selected_rows())
        self.select_btn.setText(
            "Deselect all" if total and n == total else "Select all"
        )
        suffix = f"selected ({n})" if n else "all"
        self.sync_batch_btn.setText(f"Sync {suffix}")
        self.watch_batch_btn.setText(f"Watch {suffix}")
        for btn in (self.select_btn, self.sync_batch_btn, self.watch_batch_btn):
            btn.setEnabled(total > 0)

    def toggle_select_all(self):
        all_selected = bool(self.rows) and len(self.selected_rows()) == len(self.rows)
        for row in self.rows:
            row.select_box.setChecked(not all_selected)

    def _batch(self, action: str):
        # smart: act on the selection if any, otherwise on all
        targets = self.selected_rows() or self.rows
        if not targets:
            QMessageBox.information(self, "No folders", "No folders configured.")
            return
        for row in targets:
            if action == "sync":
                row.start_sync()
            else:
                row.start_watch()

    def stop_all(self):
        for row in self.rows:
            row.stop_watch()

    def persist(self):
        save_profiles(self.profiles)

    # ---------- transfer progress (status bar) ----------

    def report_progress(self, row: ProfileRow, pct: int | None, detail: str):
        """Called by rows while unison transfers; pct=None clears the entry."""
        if pct is None:
            self._progress.pop(row, None)
        else:
            self._progress[row] = (pct, detail)
        count = len(self._progress)
        if count == 0:
            self._cycle_timer.stop()
            self._cycle_idx = 0
            self.global_progress.hide()
            self.status_label.setText("Ready")
            return
        if count > 1:
            if not self._cycle_timer.isActive():
                self._cycle_timer.start()
        else:
            self._cycle_timer.stop()
        self._cycle_idx %= count
        self._render_progress()

    def _cycle_progress(self):
        if self._progress:
            self._cycle_idx = (self._cycle_idx + 1) % len(self._progress)
            self._render_progress()

    def _render_progress(self):
        rows = list(self._progress)
        row = rows[self._cycle_idx]
        pct, detail = self._progress[row]
        prefix = f"[{self._cycle_idx + 1}/{len(rows)}]  " if len(rows) > 1 else ""
        self.status_label.setText(f"{prefix}{row.display_name()} — {detail}")
        self.global_progress.setValue(pct)
        self.global_progress.show()

    @staticmethod
    def _line_color(line: str) -> str:
        if line.startswith("$"):
            return "#7ec8ff"
        words = {tok.strip(_TOKEN_STRIP).lower() for tok in line.split()}
        if words & _ERROR_WORDS:
            return "#ff6b6b"
        if words & _WARN_WORDS:
            return "#f0a24b"
        if any(s in line.lower() for s in _SUCCESS_SNIPPETS):
            return "#6fcf7f"
        return "#c8d0da"

    def _matches_filter(self, line: str) -> bool:
        needle = self.log_filter.text().strip().lower()
        return not needle or needle in line.lower()

    def _scroll_log_to_end(self):
        bar = self.log_view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def log(self, text: str, raw: bool = False):
        stamp = "" if raw else (
            f'<span style="color:#5c6570;">[{datetime.now().strftime("%H:%M:%S")}]</span> '
        )
        appended = False
        for line in text.rstrip().splitlines():
            if not line.strip():
                continue
            html = f'{stamp}<span style="color:{self._line_color(line)};">{escape(line)}</span>'
            self._log_entries.append((html, line))
            if self._matches_filter(line):
                self.log_view.appendHtml(html)
                appended = True
        if appended:
            self._scroll_log_to_end()

    def _apply_log_filter(self):
        self.log_view.clear()
        for html, line in self._log_entries:
            if self._matches_filter(line):
                self.log_view.appendHtml(html)
        self._scroll_log_to_end()

    def _clear_log(self):
        self._log_entries.clear()
        self.log_view.clear()

    def closeEvent(self, event):
        active = [r.display_name() for r in self.rows
                  if r.process or r.watch_btn.isChecked()]
        message = "Quit UnisonMaster?"
        if active:
            message += ("\n\nActive syncs will be stopped for:\n  • "
                        + "\n  • ".join(active))
        answer = QMessageBox.question(
            self, "Quit", message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel if active else QMessageBox.StandardButton.Yes,
        )
        if answer != QMessageBox.StandardButton.Yes:
            event.ignore()
            return
        for row in self.rows:
            if row.process:
                row.stop()
        event.accept()
