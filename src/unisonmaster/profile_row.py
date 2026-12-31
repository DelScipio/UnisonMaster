"""Folder-pair card: the widget for one pair. The unison process, watch
supervisor, output parser, and deletion-guard state machine live in the
SyncEngine this row owns; the row renders the engine's state and hosts the
dialogs the engine asks for."""

import os
import shlex
import subprocess
from contextlib import contextmanager
from typing import TYPE_CHECKING

from PySide6.QtCore import QProcess, Qt, QUrl
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFrame, QHBoxLayout, QLabel, QMenu, QMessageBox,
    QProgressBar, QPushButton, QVBoxLayout,
)

from . import rclone_cmd
from .cloud_engine import CloudEngine
from .conflicts import ConflictsDialog
from .deletion_guard import DeletionsDialog, offer_wipe_recovery
from .dialogs import IgnoresDialog, ProfileDialog
from .icons import STATE_COLORS, STATE_ICONS, icon
from .log_model import DIRECTION_ARROWS, short_path
from .pair_check import GIT_WORKTREES, find_git_repos, git_summary
from .status_text import state_label
from .sync_engine import SyncEngine
from .unison_cmd import DIRECTIONS, build_argv, direction, peer, preflight, roots

if TYPE_CHECKING:
    from .main_window import MainWindow


class ElidedLabel(QLabel):
    """QLabel that shortens its text (in the middle, as suits paths) to the
    available width."""

    def __init__(self, mode=Qt.TextElideMode.ElideMiddle):
        super().__init__()
        self._mode = mode
        self._full = ""
        self.setMinimumWidth(50)
        self.setTextFormat(Qt.TextFormat.PlainText)  # shows file names

    def sizeHint(self):
        hint = super().sizeHint()
        # what the whole text needs, or a label once shortened never grows back
        hint.setWidth(self.fontMetrics().horizontalAdvance(self._full) + 6)
        return hint

    def setFullText(self, text: str):
        self._full = text
        self.updateGeometry()
        self._elide()

    def full_text(self) -> str:
        return self._full

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        width = max(self.width() - 4, 50)
        self.setText(self.fontMetrics().elidedText(
            self._full, self._mode, width))


class ProfileRow(QFrame):
    """List card: description, state icon, Ignores / Conflicts / Edit icon
    buttons, Sync / Watch buttons, and an overflow menu (open folder, copy
    command, delete)."""

    def __init__(self, main: "MainWindow", profile: dict):
        super().__init__()
        self.main = main
        self.profile = profile
        self.engine = self._new_engine()
        self._deletions_dlg: DeletionsDialog | None = None
        self._resume_watch = False  # a dialog paused the watch, see _paused
        self._git_checked = False
        self.setObjectName("card")

        self.local_label = ElidedLabel(Qt.TextElideMode.ElideRight)
        self.local_label.setObjectName("pairname")
        self.remote_label = QLabel()
        self.remote_label.setObjectName("subtle")
        self.remote_label.setWordWrap(True)

        self.status = QLabel()
        self.state_label = ElidedLabel(Qt.TextElideMode.ElideRight)
        self.state_label.setObjectName("subtle")

        self.ignores_btn = self._icon_button("filter", "Ignore patterns")
        self.conflicts_btn = self._icon_button(
            "merge", "Inspect files changed on both sides and pick a direction")
        self.edit_btn = self._icon_button("edit", "Edit this pair")
        self._refresh_label()

        self.sync_btn = QPushButton(icon("sync", "#ffffff"), "Sync")
        self.sync_btn.setObjectName("accent")
        self.watch_btn = QPushButton(icon("watch", "#ffffff"), "Watch")
        self.watch_btn.setCheckable(True)
        self.watch_btn.setObjectName("watch")
        self.watch_btn.setToolTip("Keep this pair continuously in sync")

        self.menu_btn = self._icon_button("more", "More actions")
        self.menu_btn.setMenu(self._build_menu())

        self.pending_btn = QPushButton()
        self.pending_btn.setObjectName("danger")
        self.pending_btn.setToolTip(
            "Deletions held back by the deletion guard — click to review")
        self.pending_btn.hide()
        self.pending_btn.clicked.connect(self._open_deletions_dialog)
        self.conflict_btn = QPushButton()
        self.conflict_btn.setToolTip(
            "Files changed on both sides: nothing is copied until you pick a "
            "version — click to review")
        self.conflict_btn.hide()
        self.conflict_btn.clicked.connect(self.manage_conflicts)

        self.ignores_btn.clicked.connect(self.edit_ignores)
        self.conflicts_btn.clicked.connect(self.manage_conflicts)
        self.edit_btn.clicked.connect(self.edit_profile)
        self.sync_btn.clicked.connect(self._sync_clicked)
        self.watch_btn.clicked.connect(self.toggle_watch)

        self.select_box = QCheckBox()
        self.select_box.setToolTip("Include in 'selection' actions")

        # everything on one line: name on the left, state and actions right
        header = QHBoxLayout()
        header.setSpacing(6)
        header.addWidget(self.select_box)
        header.addWidget(self.status)
        header.addWidget(self.local_label)
        header.addStretch(1)
        header.addWidget(self.state_label)
        header.addSpacing(6)
        for b in (self.ignores_btn, self.conflicts_btn, self.edit_btn):
            header.addWidget(b)
        header.addSpacing(4)
        header.addWidget(self.sync_btn)
        header.addWidget(self.watch_btn)
        header.addWidget(self.menu_btn)

        pending_row = QHBoxLayout()
        pending_row.addWidget(self.pending_btn)
        pending_row.addWidget(self.conflict_btn)
        pending_row.addStretch()

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(6)
        self.progress_bar.hide()

        self.activity_label = ElidedLabel()
        self.activity_label.setObjectName("subtle")
        self.activity_label.hide()

        body = QVBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(5)
        body.addLayout(header)
        body.addWidget(self.remote_label)
        body.addLayout(pending_row)
        body.addWidget(self.progress_bar)
        body.addWidget(self.activity_label)

        # state-coloured stripe down the left edge, readable at a glance
        self.stripe = QFrame()
        self.stripe.setObjectName("stripe")
        self.stripe.setFixedWidth(3)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 9, 14, 9)
        layout.setSpacing(11)
        layout.addWidget(self.stripe)
        layout.addLayout(body)

        self._set_status("idle")

    def _new_engine(self) -> SyncEngine:
        kind = CloudEngine if "cloud" in self.profile else SyncEngine
        return kind(self, self.main, self.profile)

    @staticmethod
    def _icon_button(name: str, tip: str) -> QPushButton:
        btn = QPushButton(icon(name), "")
        btn.setObjectName("iconbtn")
        btn.setToolTip(tip)
        btn.setAccessibleName(tip)
        return btn

    def _build_menu(self) -> QMenu:
        menu = QMenu(self)
        open_action = QAction(icon("folder"), "Open local folder", self)
        open_action.triggered.connect(self._open_local)
        copy_action = QAction(icon("sync"), "Copy full command", self)
        copy_action.triggered.connect(self._copy_command)
        remove_action = QAction(icon("trash", "#ff6b6b"), "Remove pair…", self)
        remove_action.triggered.connect(self.delete_profile)
        menu.addAction(open_action)
        menu.addAction(copy_action)
        menu.addSeparator()
        menu.addAction(remove_action)
        return menu

    def _open_local(self):
        ok = QDesktopServices.openUrl(QUrl.fromLocalFile(self.profile["local"]))
        if not ok:
            self.main.log(
                f"ERROR: could not open local folder {self.profile['local']} "
                "(missing, or no handler registered).", level="error")

    def _copy_command(self):
        """A shell-pasteable, one-shot sync run of this profile at the
        current settings. It omits the per-run -sshcmd wrapper that
        prepare_unison_process adds to the real invocation (there is
        nothing to paste for a throwaway temp file, and for password
        profiles that wrapper is what runs `sshpass -e ssh`, so this
        command has no password handling either), and in watch mode the
        real run also appends -repeat watch|<secs>, which this one-shot
        command does not."""
        cloud = "cloud" in self.profile
        problem = (rclone_cmd.preflight(self.profile) if cloud
                   else direction(self.profile) not in DIRECTIONS and preflight(self.profile))
        if problem:
            self.main.log(f"✕ {problem}", level="error")
            return
        if cloud:
            step = "check" if direction(self.profile) == "both" else "copy"
            argv = [rclone_cmd.find_rclone(), *rclone_cmd.prepare(self.profile, step)]
        else:
            argv = ["unison", *build_argv(self.profile, watch=False, poll_fallback=False)]
        # the backup folder of a one-way copy is relative to the home folder
        QApplication.clipboard().setText(
            ("cd && " if "-backupdir" in argv else "") + shlex.join(argv))
        self.main.log(f"Full {'rclone' if cloud else 'unison'} command for "
                      f"{self.display_name()} copied to the clipboard.")

    # ---------- process handle (read-only view onto the engine) ----------

    @property
    def process(self) -> QProcess | None:
        return self.engine.process

    def display_name(self) -> str:
        return self.profile.get("name") or os.path.basename(self.profile["local"].rstrip("/"))

    def _refresh_label(self):
        p = self.profile
        self.local_label.setFullText(self.display_name())
        self.local_label.setToolTip(self.display_name())
        # in a narrow window the state gives way first: its icon still shows
        self.local_label.setMinimumWidth(min(self.local_label.sizeHint().width(), 110))
        port = f":{p['port']}" if p.get("port", 22) != 22 else ""
        arrow = DIRECTION_ARROWS.get(direction(p), "?")
        self.remote_label.setText(
            f"{short_path(p['local'])}  {arrow}  {peer(p)}{port}{':' if 'cloud' in p else ''} {p['remote']}"
        )
        self.remote_label.setToolTip(
            f"{p['local']}\n{arrow} {roots(p)[1]}"
        )
        two_way = direction(p) == "both"
        if two_way and "cloud" in p:
            self.conflicts_btn.setEnabled(False)
            self.conflicts_btn.setToolTip(
                "Cloud pairs keep both versions of a conflict, side by side in the folder")
            return
        self.conflicts_btn.setEnabled(two_way)
        self.conflicts_btn.setToolTip(
            "Inspect files changed on both sides and pick a direction" if two_way
            else "A one-way copy has no conflicts: the side it copies from always wins")

    # ---------- rendering (called by the engine) ----------

    def _set_status(self, state: str):
        tips = {"idle": "Idle", "connect": "Connecting…", "running": "Syncing…",
                "watching": "Watching for changes",
                "retry": "Connection lost — retrying",
                "offline": f"{peer(self.profile)} is off or out of reach",
                "error": "Last attempt failed"}
        self._state = state
        color = STATE_COLORS[state]
        self.status.setPixmap(
            icon(STATE_ICONS[state], color).pixmap(15, 15))
        self.status.setToolTip(tips[state])
        self.stripe.setStyleSheet(f"background: {color}; border-radius: 2px;")
        self._render_state_label()

    def _render_state_label(self):
        text = state_label(
            self._state,
            pct=self.engine._pct,
            poll=self.engine._poll_fallback or "cloud" in self.profile,
            poll_secs=self.engine.poll_secs,
            retry_secs=self.engine._retry_secs,
            last_sync=self.profile.get("last_sync"),
        )
        self.state_label.setFullText(text)
        self.state_label.setToolTip(text)

    def current_state(self) -> str:
        return self._state

    def _set_activity(self, text: str):
        if text:
            self.activity_label.setFullText(text)
            self.activity_label.show()
        else:
            self.activity_label.hide()

    def show_progress(self, pct: int, detail: str):
        if self._state != "running":
            self._set_status("running")
        else:
            self._render_state_label()
        self.progress_bar.setValue(pct)
        self.progress_bar.setToolTip(detail)
        if not self.progress_bar.isVisible():
            self.progress_bar.show()

    def hide_progress(self):
        self.progress_bar.hide()
        self.progress_bar.setValue(0)

    def on_pending_changed(self):
        n = len(self.engine._pending_deletions)
        if n:
            self.pending_btn.setText(f"⚠ {n} deletion{'s' if n != 1 else ''} pending")
            self.pending_btn.show()
        else:
            self.pending_btn.hide()
        n = len(self.engine.conflicts)
        self.conflict_btn.setText(f"⚠ {n} conflict{'s' if n != 1 else ''} to settle")
        self.conflict_btn.setVisible(n > 0)

    # ---------- watch/sync toggles (called by the engine) ----------

    def is_watch_on(self) -> bool:
        return self.watch_btn.isChecked()

    def set_watch_on(self, on: bool):
        self.watch_btn.setChecked(on)

    def set_sync_enabled(self, enabled: bool):
        """Off while unison runs; a one-shot sync offers Stop instead."""
        stop = not enabled and not self.engine._last_watch
        self.sync_btn.setEnabled(enabled or stop)
        self.sync_btn.setText("Stop" if stop else "Sync")
        self.sync_btn.setToolTip("Stop this sync; the next one carries on" if stop else "")

    # ---------- dialogs the engine asks for ----------

    def request_deletions_prompt(self):
        self._open_deletions_dialog()

    def request_hostkey_fix(self):
        self._offer_hostkey_fix()

    def request_wipe_recovery(self, resume_watch: bool):
        if "cloud" not in self.profile:
            offer_wipe_recovery(self, resume_watch)
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("One side is empty")
        box.setText(f"One side of “{self.display_name()}” has no files left.")
        box.setInformativeText(
            "Nothing was synced. If the files are gone by mistake, copy them back from the "
            "side that still has them. If you did delete them all, delete them on the other "
            "side by hand: UnisonMaster never empties a folder for you.")
        copy_btn = box.addButton("Copy the files back", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() is copy_btn:
            self.engine.settle("resync")
            self.start_watch() if resume_watch else self.run_sync()

    def _settle_cloud_deletions(self):
        """The guard of a cloud pair: apply all the held deletions, or none."""
        if self._blocked():
            return
        held = sorted(self.engine._pending_deletions)
        here = sum(side == "local" for _rel, side in held)
        name = self.profile["cloud"]
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Confirm deletions")
        box.setText(f"“{self.display_name()}” has {len(held)} "
                    f"deletion{'s' if len(held) != 1 else ''} to confirm.")
        box.setInformativeText(
            f"Deleted on this computer: {here}. Deleted in {name}: {len(held) - here}.\n\n"
            "Deleting them on the other side too moves those copies to the backups. "
            "Bringing them back copies them again to the side that lost them, unless "
            "something new is there by now. "
            "Nothing in this pair syncs until you decide.")
        box.setDetailedText("\n".join(
            f"{rel}   (deleted {'on this computer' if side == 'local' else 'in ' + name})"
            for rel, side in held))
        apply_btn = box.addButton("Delete on both sides", QMessageBox.ButtonRole.DestructiveRole)
        back_btn = box.addButton("Bring them back", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(box.addButton("Decide later", QMessageBox.ButtonRole.RejectRole))
        watching = self.watch_btn.isChecked()
        with self._paused():
            box.exec()
            clicked = box.clickedButton()
            if clicked in (apply_btn, back_btn):
                self.engine.settle("apply" if clicked is apply_btn else "back")
        # a watch was just started again by _paused, with the answer
        if clicked in (apply_btn, back_btn) and not watching:
            self.run_sync()

    # ---------- actions ----------

    def _blocked(self) -> bool:
        """True (after telling the user) while a one-shot sync or a dialog's
        own run is using this pair. A watch does not block: see _paused."""
        if not self.engine.is_busy() or (
                self.watch_btn.isChecked() and not self.engine._on_hold):
            return False
        QMessageBox.information(
            self, "Pair in use",
            "This pair is syncing right now. Wait until it is done, or stop it first.")
        return True

    @contextmanager
    def _paused(self):
        """Take unison off this pair, putting an active watch back after."""
        self._resume_watch = self.watch_btn.isChecked()
        if self._resume_watch:
            self.stop_watch()
            self.engine.wait_stopped()
        self.engine.hold()
        try:
            yield
        finally:
            self.engine.release()
            if self._resume_watch:  # unless Stop all was used meanwhile
                self.start_watch()

    def _apply_changes(self, new: dict):
        """Switch to an edited profile. A running unison keeps the settings it
        was started with, so an active watch is restarted."""
        old = dict(self.profile)

        def change():
            self.profile.clear()
            self.profile.update(new)
            if self._deletions_dlg:
                self._deletions_dlg.close()
            self.engine.forget_pending()
            if ("cloud" in old) != ("cloud" in new):
                self.engine = self._new_engine()
            if roots(old) != roots(new):
                self.profile.pop("last_sync", None)
            self.main.persist()

        cosmetic = {"name", "autostart", "last_sync"}
        # absent and empty mean the same
        before, after = ({"direction": "both", **p} for p in (old, new))
        if any((before.get(k) or None) != (after.get(k) or None)
               for k in (before.keys() | after.keys()) - cosmetic):
            with self._paused():
                change()
        else:
            self.profile.update(new)
            self.main.persist()
        self._refresh_label()
        self._render_state_label()
        self.main._refresh_pairs()

    def edit_ignores(self):
        if self._blocked():
            return
        dlg = IgnoresDialog(self, self.profile.get("ignores", []), self.profile["local"])
        if dlg.exec():
            self._apply_changes({**self.profile, "ignores": dlg.ignores()})

    def manage_conflicts(self):
        if "cloud" in self.profile:
            QMessageBox.information(
                self, "Both versions were kept",
                "These files changed on both sides. Both versions are now in the folder, "
                "with “conflict” and a number in their names: the lower number is the "
                f"version from this computer, the higher one from {self.profile['cloud']}. "
                "Rename the one you want and delete the other.\n\n  "
                + "\n  ".join(sorted(self.engine.conflicts)[:20]))
            self.engine.conflicts.clear()
            self.on_pending_changed()
            return
        if self._blocked():
            return
        with self._paused():
            ConflictsDialog(self).exec()

    def edit_profile(self):
        if self._blocked():
            return
        dlg = ProfileDialog(self, self.profile)
        dlg.others = [p for p in self.main.profiles if p is not self.profile]
        if dlg.exec():
            # over the current one: the dialog does not know every key. Those of
            # the other kind of pair must not stay behind.
            kept = {k: v for k, v in self.profile.items() if k not in (
                "cloud", "host", "port", "user", "password", "servercmd")}
            self._apply_changes({
                **kept, **dlg.profile(),
                "ignores": self.profile.get("ignores", []),
            })

    def delete_profile(self):
        if self._blocked():
            return
        p = self.profile
        extra = "\n\nThe active watch for this folder will be stopped." if self.watch_btn.isChecked() else ""
        answer = QMessageBox.question(
            self, "Remove pair",
            f"Remove this pair from the list?\n\n{p['local']}\n⇄ "
            f"{roots(p)[1]}\n\n"
            f"No files are deleted, only the configuration.{extra}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        # also cancels a pending retry, which would outlive the card
        self.stop_watch()
        self.engine.wait_stopped()
        self.main.remove_row(self)

    def _sync_clicked(self):
        if self.process:
            self.stop()
        else:
            self.run_sync()

    def run_sync(self):
        self.engine._start_unison(watch=False)

    def start_sync(self):
        """Quiet sync for batch actions: skips if a process is already running."""
        if self.engine.is_busy():
            self.main.log(f"[{self.display_name()}] skipped: a process is already running.")
            return
        self.engine._start_unison(watch=False)

    def start_watch(self):
        """Enable watch for batch actions, as if the button were clicked."""
        if self.watch_btn.isChecked():
            self.main.log(f"[{self.display_name()}] already watching.")
            return
        self.watch_btn.setChecked(True)
        self.toggle_watch()

    def stop_watch(self):
        if self.watch_btn.isChecked():
            self.watch_btn.setChecked(False)
        self.engine.stop()

    def stop_everything(self):
        """Stop all: the watch or sync, and what a dialog is running here."""
        self._resume_watch = False
        self.stop_watch()
        if self._deletions_dlg:
            self._deletions_dlg.cancel()
        self.engine.cancel_job()

    def _warn_about_git(self):
        """Once per session, when a two-way watch starts on Git repositories."""
        if self._git_checked or direction(self.profile) != "both":
            return
        self._git_checked = True
        if set(GIT_WORKTREES) <= set(self.profile.get("ignores", [])):
            return
        repos = find_git_repos(self.profile["local"])
        if repos:
            self.main.log(
                f"[{self.display_name()}] {git_summary(repos)} "
                "Use Git on one side at a time, and see Ignores for the Git files that "
                "should stay on one computer.", level="warn")

    def toggle_watch(self):
        if self.watch_btn.isChecked():
            self._warn_about_git()
            self.engine._stopping = False
            self.engine._restart_delay = 5
            self.engine._start_unison(watch=True)
        else:
            if self._deletions_dlg:
                self._deletions_dlg.forget_watch()
            self.engine.stop()

    def stop(self):
        self.engine.stop()

    # ---------- deletion guard dialog ----------

    def _open_deletions_dialog(self):
        if not self.engine._pending_deletions:
            return
        if "cloud" in self.profile:
            self._settle_cloud_deletions()
            return
        if self._deletions_dlg is not None:
            self._deletions_dlg.add_deletions(
                dict(self.engine._pending_deletions), self.engine.replaced)
            self._deletions_dlg.raise_()
            self._deletions_dlg.activateWindow()
            return
        dlg = DeletionsDialog(
            self, dict(self.engine._pending_deletions), self.engine.replaced)
        dlg.finished.connect(self._deletions_dialog_closed)
        self._deletions_dlg = dlg
        dlg.show()  # non-modal: the watch keeps running underneath

    def _deletions_dialog_closed(self, _result: int):
        self._deletions_dlg = None

    def deletions_handled(self, rels: list[str]):
        """Called by DeletionsDialog after a successful apply/restore run."""
        self.engine.deletions_handled(rels)

    # ---------- host key recovery ----------

    def _hostkey_spec(self) -> str:
        p = self.profile
        return f"[{p['host']}]:{p['port']}" if p["port"] != 22 else p["host"]

    def _offer_hostkey_fix(self):
        spec = self._hostkey_spec()
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Server host key has changed")
        box.setText(
            f"SSH refused the connection because the key for <b>{spec}</b> no longer "
            "matches the one saved in known_hosts."
        )
        box.setInformativeText(
            "This is normal if the server or container was reinstalled/recreated, "
            "but it can also indicate a man-in-the-middle (MITM) attack. "
            "Continue only if you know why the key changed.\n\n"
            f"This will run: ssh-keygen -R \"{spec}\" (backup kept in known_hosts.old)."
        )
        retry_btn = box.addButton("Clean key and retry", QMessageBox.ButtonRole.AcceptRole)
        clean_btn = box.addButton("Clean key only", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked not in (retry_btn, clean_btn):
            return
        try:
            result = subprocess.run(
                ["ssh-keygen", "-R", spec], capture_output=True, text=True, timeout=15
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.main.log(f"ERROR running ssh-keygen: {exc}", level="error")
            return
        out = (result.stdout + result.stderr).strip()
        if out:
            self.main.log(out)
        if result.returncode != 0:
            self.main.log(f"ssh-keygen -R failed (code {result.returncode}).", level="error")
            return
        self.main.log(f"Old key for {spec} removed from known_hosts.")
        if clicked is retry_btn:
            if self.engine._last_watch:
                self.start_watch()
            else:
                self.run_sync()
