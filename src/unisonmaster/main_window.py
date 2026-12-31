"""Main window: toolbar, folder-pair list, and log console."""

import shutil
import time
from datetime import datetime

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QMainWindow, QMenu, QMessageBox,
    QProgressBar, QPushButton, QScrollArea, QSplitter, QSystemTrayIcon, QVBoxLayout,
    QWidget,
)

from .config import (
    APP_ICON_SVG, CONFIG_FILE, load_profiles, load_settings, profiles_unreadable, save_profiles,
    save_settings, skipped_profiles,
)
from .deletion_guard import stop_job
from .dialogs import ProfileDialog, SettingsDialog
from .log_model import LogEvent
from .log_panel import LogPanel
from .profile_row import ProfileRow
from .sync_engine import STOP_GRACE_MS

PROGRESS_CYCLE_MS = 4000  # how often the status bar rotates between active syncs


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

        QShortcut(QKeySequence("Ctrl+Q"), self, activated=self.quit)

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

        self.no_unison_label = QLabel(
            "⚠ Unison is not installed on this computer, so no server can sync. Install "
            "the “unison” package (or put the program in ~/.local/bin).")
        self.no_unison_label.setObjectName("banner")
        self.no_unison_label.setWordWrap(True)

        self.log_panel = LogPanel()

        top = QWidget()
        top_layout = QVBoxLayout(top)
        top_layout.addLayout(toolbar)
        top_layout.addWidget(self.no_unison_label)
        top_layout.addWidget(scroll)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(top)
        splitter.addWidget(self.log_panel)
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
        self._check_unison()
        self._tray: QSystemTrayIcon | None = None
        self._told_about_tray = False
        self._update_tray()

        skipped = skipped_profiles()
        if skipped:
            self.log(
                f"Skipped {skipped} invalid saved profile{'s' if skipped != 1 else ''} in "
                f"{CONFIG_FILE}. Nothing was deleted: fix the file by hand and restart.",
                level="warn",
            )
        elif profiles_unreadable():
            self.log(
                f"✕ {CONFIG_FILE} is damaged, so no pairs could be loaded. It is left as "
                "it is; if you add pairs now, the damaged file is kept under another name.",
                level="error",
            )

    def add_profile(self):
        dlg = ProfileDialog(self)
        dlg.others = self.profiles
        if dlg.exec():
            profile = dlg.profile()
            self.profiles.append(profile)
            self.persist()
            self._add_row(profile)

    def open_settings(self):
        dlg = SettingsDialog(self, load_settings())
        if dlg.exec():
            # over the stored ones: keys written by a newer version survive
            if self._save(save_settings, {**load_settings(), **dlg.settings()}):
                self.log("Settings saved; they apply the next time a sync or watch starts.")
            self._update_tray()

    def _build_empty_panel(self) -> QWidget:
        title = QLabel("No folders yet")
        title.setStyleSheet("font-size: 18px; font-weight: bold;")
        blurb = QLabel(
            "UnisonMaster keeps local folders in sync with a remote server "
            "over SSH, or with Google Drive and OneDrive."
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
        self._refresh_pairs()

    def remove_row(self, row: ProfileRow):
        self.report_progress(row, None, "")
        # by identity: list.remove() would drop an equal duplicate instead
        self.profiles[:] = [p for p in self.profiles if p is not row.profile]
        self.persist()
        self.rows.remove(row)
        self.rows_layout.removeWidget(row)
        row.deleteLater()
        self.update_toolbar()
        self._refresh_pairs()

    def _refresh_pairs(self):
        """Rebuild the log's pair dropdown from the current rows. Needed
        whenever a row is added, removed, or renamed (edit_profile can
        change the display name via the 'name' field or the 'local' path
        fallback)."""
        self.log_panel.set_pairs([r.display_name() for r in self.rows])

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
            row.stop_everything()

    def persist(self):
        self._save(save_profiles, self.profiles)

    def _save(self, save, data) -> bool:
        """Run a config writer, reporting trouble in the log. Never raises:
        persist() is called from the sync engine, where an exception (disk
        full) would leave a watch neither running nor retrying."""
        try:
            kept = save(data)
        except OSError as exc:
            self.log(f"✕ Could not save the configuration: {exc}", level="error")
            return False
        if kept:
            self.log(f"The configuration file had been changed outside the app or was "
                     f"unreadable. That version was kept as {kept}.", level="warn")
        return True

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

    def log(self, text: str, raw: bool = False, level: str = "info"):
        """Application-level message with no pair attached.

        `raw` is accepted and ignored: it used to suppress the timestamp, and
        the panel now stamps every line. Kept so the existing call sites need
        no change.

        `level` defaults to "info" so the many call sites that never
        classified their own severity keep behaving exactly as before; pass
        "warn"/"error" explicitly at sites that know they're reporting a
        failure.
        """
        for line in text.rstrip().splitlines():
            if line.strip():
                self.log_panel.log(line, level=level)

    def log_event(self, pair: str, level: str, message: str):
        """A classified line from one pair's unison process."""
        self.log_panel.append(LogEvent(
            when=datetime.now().timestamp(), pair=pair, level=level, message=message
        ))

    # ---------- start, background and quit ----------

    def start_autostart(self):
        """Start the watches of the pairs that ask for it."""
        for row in self.rows:
            if row.profile.get("autostart") is True:
                row.start_watch()

    def _check_unison(self):
        only_cloud = bool(self.profiles) and all("cloud" in p for p in self.profiles)
        self.no_unison_label.setVisible(not only_cloud and shutil.which("unison") is None)

    def changeEvent(self, event):
        super().changeEvent(event)
        # it may have been installed since
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            self._check_unison()

    def bring_to_front(self):
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def _update_tray(self):
        """A tray icon exists while "keep syncing" is on."""
        if not load_settings()["keep_running"]:
            if self._tray:
                self._tray.hide()
                self._tray = None
            return
        if self._tray:
            return
        menu = QMenu(self)
        menu.addAction("Show UnisonMaster", self.bring_to_front)
        menu.addAction("Stop all", self.stop_all)
        menu.addSeparator()
        menu.addAction("Quit", self.quit)
        self._tray = QSystemTrayIcon(QIcon(str(APP_ICON_SVG)), self)
        self._tray.setToolTip("UnisonMaster")
        self._tray.setContextMenu(menu)
        self._tray.activated.connect(
            lambda reason: reason == QSystemTrayIcon.ActivationReason.Trigger
            and self.bring_to_front())
        self._tray.show()

    def closeEvent(self, event):
        if load_settings()["keep_running"]:
            event.ignore()
            self._to_background()
        elif self._confirm_quit():
            event.accept()
            self.shutdown()
        else:
            event.ignore()

    def _to_background(self):
        self._update_tray()
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.showMinimized()  # hidden, there would be no way back
            return
        self.hide()
        if not self._told_about_tray:
            self._told_about_tray = True
            self._tray.showMessage(
                "UnisonMaster keeps running", "Quit it from this icon's menu.")

    def quit(self):
        """Quit for real, even when closing the window only hides it."""
        if self._confirm_quit():
            self.shutdown()

    def _confirm_quit(self) -> bool:
        active = [r.display_name() for r in self.rows
                  if r.engine.is_busy() or r.watch_btn.isChecked()]
        message = "Quit UnisonMaster?"
        if active:
            message += ("\n\nActive syncs will be stopped for:\n  • "
                        + "\n  • ".join(active))
        answer = QMessageBox.question(
            self, "Quit", message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel if active else QMessageBox.StandardButton.Yes,
        )
        return answer == QMessageBox.StandardButton.Yes

    def shutdown(self, ms: int = STOP_GRACE_MS):
        """Stop everything for good and leave, giving unison up to ms to tidy
        up. Killing it would leave partial copies in the synced folders."""
        self.hide()
        for row in self.rows:
            row.engine.shutdown()
        for widget in QApplication.topLevelWidgets():
            if isinstance(widget, QDialog) and widget.isVisible():
                widget.done(0)  # stops the unison a dialog is running
        deadline = time.monotonic() + ms / 1000
        for row in self.rows:
            stop_job(row.engine.job)
            row.engine.wait_stopped(max(0, int((deadline - time.monotonic()) * 1000)))
        QApplication.quit()
