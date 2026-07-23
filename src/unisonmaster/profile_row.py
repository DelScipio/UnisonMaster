"""Folder-pair card: owns the unison QProcess and the watch supervisor."""

import os
import re
import subprocess
import time
from html import escape
from typing import TYPE_CHECKING

from PySide6.QtCore import QProcess, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QFrame, QHBoxLayout, QLabel, QMessageBox, QProgressBar,
    QPushButton, QVBoxLayout,
)

from .config import POLL_INTERVAL_SEC
from .conflicts import ConflictsDialog
from .deletion_guard import (
    DeletionsDialog, deletion_direction, is_replica_wipe, offer_wipe_recovery,
    skipped_deletion_path,
)
from .dialogs import IgnoresDialog, ProfileDialog
from .status_text import state_label, transfer_activity
from .unison_cmd import (
    cleanup_wrapper, common_args, deletion_guard_args, process_env_and_sshcmd, roots,
)

# transfer progress lines rewritten in place by unison, e.g.
#   5% 0/1 (139 MiB of 2.38 GiB) 2.4 MiB/s 00:13:30 ETA
_PROGRESS_RE = re.compile(r"^\s*(\d{1,3})%\s+(.*\bETA)\s*$")

# scan spinner rewritten in place during "Looking for changes", e.g.
#   \ GammaSegmenter/RawSets/_consumed/bs80k_wholebody/headANT/1909.jpg
_SPINNER_RE = re.compile(r"^[\\|/-] ")

# chatter hidden from the log so only per-file lines and results remain
_NOISE_SNIPPETS = (
    "Contacting server",
    "Looking for changes",
    "Waiting for changes from server",
    "Reconciling changes",
    "Propagating updates",
    "started propagating changes",
    "finished propagating changes",
    "Saving synchronizer state",
    "Sleeping for",
    "[BGN]",
)

if TYPE_CHECKING:
    from .main_window import MainWindow


class ElidedLabel(QLabel):
    """QLabel that middle-elides its text to the available width."""

    def __init__(self):
        super().__init__()
        self._full = ""
        self.setMinimumWidth(50)

    def setFullText(self, text: str):
        self._full = text
        self._elide()

    def full_text(self) -> str:
        return self._full

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        width = max(self.width() - 4, 50)
        self.setText(self.fontMetrics().elidedText(
            self._full, Qt.TextElideMode.ElideMiddle, width))


class ProfileRow(QFrame):
    """List card: description + Ignores / Sync / Watch / Edit / Delete buttons."""

    def __init__(self, main: "MainWindow", profile: dict):
        super().__init__()
        self.main = main
        self.profile = profile
        self.process: QProcess | None = None
        self._askpass_file: str | None = None
        self._output_tail = ""
        self._line_buf = ""
        self._last_watch = False
        self._stopping = False          # the user stopped the watch on purpose
        self._poll_fallback = False     # no remote fsmonitor: periodic polling
        self._restart_delay = 5         # auto-restart backoff (seconds)
        self._start_time = 0.0
        self._pct: int | None = None    # last transfer percentage this run
        self._activity_file: str | None = None  # last per-file action line
        self._retry_secs = 0            # delay shown by the retry label
        self._last_sync_saved = 0.0     # last_sync value most recently persisted to disk
        # deletion guard: skipped paths seen this round / currently pending /
        # already shown to the user (auto-open only on NEW entries)
        self._held_deletions: list[str] = []
        self._pending_deletions: set[tuple[str, str]] = set()
        self._prompted_deletions: set[tuple[str, str]] = set()
        self._deletions_dlg: DeletionsDialog | None = None
        self.setObjectName("card")

        # single supervisor timer: rescheduling replaces any pending retry,
        # so a watch can never spawn two concurrent restart loops
        self._retry_timer = QTimer(self)
        self._retry_timer.setSingleShot(True)
        self._retry_timer.timeout.connect(self._restart_watch)

        self.local_label = QLabel()
        self.remote_label = QLabel()
        self.remote_label.setObjectName("subtle")
        self.remote_label.setWordWrap(True)
        self._refresh_label()

        self.status = QLabel("●")
        self.status.setToolTip("Idle")
        self.state_label = QLabel()
        self.state_label.setObjectName("subtle")
        self._set_status("idle")

        self.ignores_btn = QPushButton("Ignores")
        self.conflicts_btn = QPushButton("Conflicts")
        self.conflicts_btn.setToolTip("Inspect files changed on both sides and pick a direction")
        self.sync_btn = QPushButton("Sync")
        self.sync_btn.setObjectName("accent")
        self.watch_btn = QPushButton("Watch")
        self.watch_btn.setCheckable(True)
        self.watch_btn.setObjectName("watch")
        edit_btn = QPushButton("Edit")
        del_btn = QPushButton("Delete")
        del_btn.setObjectName("danger")

        self.pending_btn = QPushButton()
        self.pending_btn.setObjectName("danger")
        self.pending_btn.setToolTip(
            "Deletions held back by the deletion guard — click to review")
        self.pending_btn.hide()
        self.pending_btn.clicked.connect(self._open_deletions_dialog)

        self.ignores_btn.clicked.connect(self.edit_ignores)
        self.conflicts_btn.clicked.connect(self.manage_conflicts)
        self.sync_btn.clicked.connect(self.run_sync)
        self.watch_btn.clicked.connect(self.toggle_watch)
        edit_btn.clicked.connect(self.edit_profile)
        del_btn.clicked.connect(self.delete_profile)

        self.select_box = QCheckBox()
        self.select_box.setToolTip("Include in 'selection' actions")

        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(self.select_box)
        header.addWidget(self.status)
        header.addWidget(self.local_label)
        header.addStretch()
        header.addWidget(self.state_label)

        buttons_row = QHBoxLayout()
        buttons_row.setSpacing(6)
        buttons_row.addStretch()
        buttons_row.addWidget(self.pending_btn)
        for b in (self.ignores_btn, self.conflicts_btn, self.sync_btn,
                  self.watch_btn, edit_btn, del_btn):
            buttons_row.addWidget(b)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(6)
        self.progress_bar.hide()

        self.activity_label = ElidedLabel()
        self.activity_label.setObjectName("subtle")
        self.activity_label.hide()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(6)
        layout.addLayout(header)
        layout.addWidget(self.remote_label)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.activity_label)
        layout.addLayout(buttons_row)

    def display_name(self) -> str:
        return self.profile.get("name") or os.path.basename(self.profile["local"].rstrip("/"))

    def _refresh_label(self):
        p = self.profile
        self.local_label.setText(f"<b>{escape(self.display_name())}</b>")
        self.remote_label.setText(
            f"{p['local']}  ⇄  ssh://{p['user']}@{p['host']}:{p['port']}/{p['remote']}"
        )

    def _set_status(self, state: str):
        colors = {"idle": "gray", "connect": "deepskyblue", "running": "orange",
                  "watching": "green", "retry": "#f0a24b", "error": "red"}
        tips = {"idle": "Idle", "connect": "Connecting…", "running": "Syncing…",
                "watching": "Watching for changes",
                "retry": "Connection lost — retrying",
                "error": "Last attempt failed"}
        self._state = state
        self.status.setStyleSheet(f"color: {colors[state]}; font-size: 16px;")
        self.status.setToolTip(tips[state])
        self._render_state_label()

    def _render_state_label(self):
        self.state_label.setText(state_label(
            self._state,
            pct=self._pct,
            poll=self._poll_fallback,
            retry_secs=self._retry_secs,
            last_sync=self.profile.get("last_sync"),
        ))

    # ---------- actions ----------

    def edit_ignores(self):
        dlg = IgnoresDialog(self, self.profile.get("ignores", []), self.profile["local"])
        if dlg.exec():
            self.profile["ignores"] = dlg.ignores()
            self.main.persist()

    def manage_conflicts(self):
        if self.process:
            QMessageBox.information(
                self, "Sync in progress",
                "Stop the sync/watch for this pair before managing conflicts.\n"
                "Unison locks the replicas while it is running.",
            )
            return
        ConflictsDialog(self).exec()

    def edit_profile(self):
        dlg = ProfileDialog(self, self.profile)
        if dlg.exec():
            new = dlg.profile()
            new["ignores"] = self.profile.get("ignores", [])
            if "last_sync" in self.profile:
                new["last_sync"] = self.profile["last_sync"]
            self.profile.clear()
            self.profile.update(new)
            self.main.persist()
            self._refresh_label()
            self._render_state_label()

    def delete_profile(self):
        p = self.profile
        extra = "\n\nThe active watch for this folder will be stopped." if self.watch_btn.isChecked() else ""
        answer = QMessageBox.question(
            self, "Delete synced folder",
            f"Remove this pair from the list?\n\n{p['local']}\n⇄ "
            f"ssh://{p['user']}@{p['host']}:{p['port']}/{p['remote']}\n\n"
            f"No files are deleted, only the configuration.{extra}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self.process:
            self.watch_btn.setChecked(False)
            self.stop()
        self.main.remove_row(self)

    def run_sync(self):
        self._start_unison(watch=False)

    def start_sync(self):
        """Quiet sync for batch actions: skips if a process is already running."""
        if self.process:
            self.main.log(f"[{self.display_name()}] skipped: a process is already running.")
            return
        self._start_unison(watch=False)

    def start_watch(self):
        """Enable watch for batch actions, as if the button were clicked."""
        if self.watch_btn.isChecked():
            self.main.log(f"[{self.display_name()}] already watching.")
            return
        if self.process:
            self.main.log(f"[{self.display_name()}] skipped: a process is already running.")
            return
        self.watch_btn.setChecked(True)
        self.toggle_watch()

    def stop_watch(self):
        if self.watch_btn.isChecked():
            self.watch_btn.setChecked(False)
        self.stop()

    def toggle_watch(self):
        if self.watch_btn.isChecked():
            self._stopping = False
            self._restart_delay = 5
            self._start_unison(watch=True)
        else:
            self.stop()

    def stop(self):
        self._stopping = True
        self._retry_timer.stop()
        if self.process:
            self.process.terminate()
            if not self.process.waitForFinished(3000):
                self.process.kill()
        elif self._state == "retry":
            # cancelled during the retry wait: nothing left to finish and
            # flip the status back, or the card would show "retry" forever
            self._set_status("idle")

    # ---------- unison ----------

    def _unison_args(self, watch: bool) -> list[str]:
        # ssh://user@host:port//abs for absolute paths; single / for home-relative
        args = (roots(self.profile)
                + ["-batch", "-auto", "-prefer", "newer"]
                + deletion_guard_args(self.profile)
                + common_args(self.profile))
        if watch:
            args += ["-repeat", str(POLL_INTERVAL_SEC) if self._poll_fallback else "watch"]
        return args

    def _start_unison(self, watch: bool):
        if self.process:
            self.main.log(f"[{self.display_name()}] a process is already running.")
            self.watch_btn.setChecked(watch)
            return

        proc = QProcess(self)
        program = "unison"
        args = self._unison_args(watch)

        env, extra, wrapper = process_env_and_sshcmd(self.profile)
        self._askpass_file = wrapper
        args += extra

        proc.setProcessEnvironment(env)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.readyReadStandardOutput.connect(lambda: self._on_output(proc))
        proc.finished.connect(self._on_finished)
        proc.errorOccurred.connect(self._on_error)

        self._output_tail = ""
        self._line_buf = ""
        self._held_deletions = []
        self._last_watch = watch
        self._start_time = time.monotonic()
        self._pct = None
        self.process = proc
        self._set_status("connect")
        self.sync_btn.setEnabled(False)
        self._retry_timer.stop()  # this start supersedes any pending retry
        self.main.log(f"$ unison {' '.join(args)}")
        proc.start(program, args)

    def _on_output(self, proc: QProcess):
        text = bytes(proc.readAllStandardOutput()).decode(errors="replace")
        self._output_tail = (self._output_tail + text)[-4000:]
        # progress lines are rewritten in place with \r, so split on both
        parts = re.split(r"\r\n|\r|\n", self._line_buf + text)
        self._line_buf = parts.pop()
        for line in parts:
            self._handle_line(line)

    def _handle_line(self, line: str):
        m = _PROGRESS_RE.match(line)
        if m:
            self._report_progress(min(int(m.group(1)), 100), m.group(2).strip())
            return
        s = line.strip()
        if not s:
            return
        held = skipped_deletion_path(s)
        if held is not None and held not in self._held_deletions:
            self._held_deletions.append(held)
        if s.split() == ["local", "remote"]:  # reconcile column header
            return
        if _SPINNER_RE.match(s):
            self._set_activity(f"Checking {s[2:]}")
            return
        if "Connected [" in s:
            self._set_status("running")  # connection is up, scanning/syncing
            self.main.log(line, raw=True)
            return
        if any(k in s for k in _NOISE_SNIPPETS):
            # unison prints the 'skipped:' deletion-guard lines AFTER the
            # summary line, so the round can only be evaluated at a boundary
            # that comes after them: in watch mode that is the next
            # "Sleeping for" (polling fallback) or "Waiting for changes from
            # server" (fsmonitor) line, both already intercepted here. Manual
            # syncs have no such line and are flushed in _on_finished instead.
            if "Sleeping for" in s or "Waiting for changes from server" in s:
                self._round_ended()
            if "Waiting for changes from server" in s:
                self._clear_progress()  # watch burst finished
                if self._last_watch and self.process:
                    self._set_status("watching")
            return
        if "Nothing to do" in s:
            self._clear_progress()
            if self._last_watch and self.process:
                self._set_status("watching")
                return  # idle poll round, don't repeat this every 30 s
            self.main.log(line, raw=True)
            return
        if "Synchronization complete" in s:
            self._clear_progress()
            if self._last_watch and self.process:
                self._set_status("watching")  # poll round done, watch is live
        if s.startswith("[END] "):
            self._activity_file = s.removeprefix("[END] ")
            self._set_activity(self._activity_file)
        self.main.log(line, raw=True)

    # ---------- deletion guard ----------

    def _round_ended(self) -> bool:
        """Evaluate the deletions unison held back during the round that
        just finished (watch rounds and manual syncs alike). Returns True
        if THIS round held any deletions.

        A round is a FULL scan (manual sync, or watch with the polling
        fallback: -repeat 30 always re-lists everything) or a PARTIAL round
        (fsmonitor watch: an event-triggered round only re-lists the paths
        that changed, so an unrelated event or a spurious empty round must
        not blank out deletions a previous round already found). Full
        rounds replace the pending set; partial rounds only union new
        entries in, and an empty partial round leaves prompted state alone.
        """
        held, self._held_deletions = self._held_deletions, []
        this_round = {
            (rel, deletion_direction(self.profile["local"], rel)) for rel in held
        }
        full_round = not self._last_watch or self._poll_fallback
        if full_round:
            self._pending_deletions = this_round
            if not self._pending_deletions:
                self._prompted_deletions.clear()
        else:
            self._pending_deletions |= this_round
        self._update_pending_badge()
        if self._pending_deletions - self._prompted_deletions:
            self._prompted_deletions |= self._pending_deletions
            self._open_deletions_dialog()
        # displayed timestamp is always fresh; disk write at most once a minute
        # (polling watch ends a round every 30 s), tracked against the last
        # value actually persisted so a steady 30 s cadence still saves hourly
        self.profile["last_sync"] = time.time()
        if self.profile["last_sync"] - self._last_sync_saved >= 60:
            self.main.persist()
            self._last_sync_saved = self.profile["last_sync"]
        return bool(this_round)

    def _update_pending_badge(self):
        n = len(self._pending_deletions)
        if n:
            self.pending_btn.setText(f"⚠ {n} deletion{'s' if n != 1 else ''} pending")
            self.pending_btn.show()
        else:
            self.pending_btn.hide()

    def _open_deletions_dialog(self):
        if not self._pending_deletions:
            return
        if self._deletions_dlg is not None:
            self._deletions_dlg.raise_()
            self._deletions_dlg.activateWindow()
            return
        dlg = DeletionsDialog(self, dict(self._pending_deletions))
        dlg.finished.connect(self._deletions_dialog_closed)
        self._deletions_dlg = dlg
        dlg.show()  # non-modal: the watch keeps running underneath

    def _deletions_dialog_closed(self, _result: int):
        self._deletions_dlg = None

    def deletions_handled(self, rels: list[str]):
        """Called by DeletionsDialog after a successful apply/restore run."""
        handled = set(rels)
        self._pending_deletions = {
            item for item in self._pending_deletions if item[0] not in handled
        }
        self._prompted_deletions = {
            item for item in self._prompted_deletions if item[0] not in handled
        }
        self._update_pending_badge()

    def _set_activity(self, text: str):
        if text:
            self.activity_label.setFullText(text)
            self.activity_label.show()
        else:
            self.activity_label.hide()

    def _report_progress(self, pct: int, detail: str):
        self._pct = pct
        self._set_activity(transfer_activity(self._activity_file, detail))
        if self._state != "running":
            self._set_status("running")
        else:
            self._render_state_label()
        self.progress_bar.setValue(pct)
        self.progress_bar.setToolTip(detail)
        if not self.progress_bar.isVisible():
            self.progress_bar.show()
        self.main.report_progress(self, pct, detail)

    def _clear_progress(self):
        self._pct = None
        self._activity_file = None
        self._set_activity("")
        self.progress_bar.hide()
        self.progress_bar.setValue(0)
        self.main.report_progress(self, None, "")

    def _on_error(self, error: QProcess.ProcessError):
        if error == QProcess.ProcessError.FailedToStart:
            self.main.log("ERROR: could not run 'unison'. Is it installed?")
            self._cleanup(failed=True)
            self.watch_btn.setChecked(False)

    def _on_finished(self, code: int, _status):
        if self._line_buf:
            self._handle_line(self._line_buf)
            self._line_buf = ""
        self.main.log(f"[{self.display_name()}] unison exited (code {code}).")
        tail = self._output_tail
        was_watch = self._last_watch
        # the process exit is itself a round boundary (the only one for a
        # manual sync, which prints no further "Sleeping for"/"Waiting for
        # changes" line): flush whatever this round held BEFORE deciding
        # whether exit 1 is a real failure, so held_ok reflects the CURRENT
        # round's result rather than a possibly-stale _pending_deletions.
        # Only exits that completed a round count (0 = clean, 1 = skips):
        # a failed connect, fatal abort (exit 3) or killed process finished
        # no round — evaluating it would blank the pending badge, re-arm
        # the auto-prompt and bump last_sync on a run that synced nothing.
        # (!= CrashExit rather than == NormalExit: tests drive _on_finished
        # with a None status, which must stay on the completed-round path)
        if code in (0, 1) and _status != QProcess.ExitStatus.CrashExit:
            round_held = self._round_ended()
        else:
            self._held_deletions = []
            round_held = False
        # exit 1 just means "some items skipped": with deletions held back
        # by the guard that is the expected, successful outcome
        held_ok = code == 1 and round_held
        self._cleanup(failed=code != 0 and not held_ok)

        if code != 0 and ("Host key verification failed" in tail
                          or "IDENTIFICATION HAS CHANGED" in tail
                          or ("Host key for" in tail and "has changed" in tail)):
            self.watch_btn.setChecked(False)
            self._offer_hostkey_fix()
            return

        if code != 0 and is_replica_wipe(tail):
            # retrying would abort the same way forever: stop the watch and
            # let the user decide what to do with the emptied replica
            self.watch_btn.setChecked(False)
            self._stopping = True
            offer_wipe_recovery(self)
            return

        if not (was_watch and self.watch_btn.isChecked() and not self._stopping):
            if was_watch:
                self.watch_btn.setChecked(False)
            return

        # daemon mode: the watch must stay alive while the button is on
        if "No file monitoring helper program found" in tail and not self._poll_fallback:
            self._poll_fallback = True
            self.main.log(
                "WARNING: 'unison-fsmonitor' is missing (on the server or locally), so instant "
                "watch mode is unavailable. Falling back to polling every 30 s. For instant "
                "watching, install unison (with unison-fsmonitor) on both sides."
            )
            self._start_unison(watch=True)
            return

        ran = time.monotonic() - self._start_time
        delay = 5 if ran > 120 else self._restart_delay
        self._restart_delay = 5 if ran > 120 else min(self._restart_delay * 2, 60)
        self.main.log(f"[{self.display_name()}] watch interrupted; retrying in {delay} s…")
        self._retry_secs = delay
        self._set_status("retry")
        self._retry_timer.start(delay * 1000)

    def _restart_watch(self):
        if self._stopping or not self.watch_btn.isChecked():
            self._set_status("idle")
            return
        if self.process:  # a manual Sync is running; wait for it to finish
            self._retry_timer.start(10_000)
            return
        self._start_unison(watch=True)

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
            self.main.log(f"ERROR running ssh-keygen: {exc}")
            return
        out = (result.stdout + result.stderr).strip()
        if out:
            self.main.log(out)
        if result.returncode != 0:
            self.main.log(f"ssh-keygen -R failed (code {result.returncode}).")
            return
        self.main.log(f"Old key for {spec} removed from known_hosts.")
        if clicked is retry_btn:
            self._start_unison(watch=self._last_watch)
            if self._last_watch:
                self.watch_btn.setChecked(True)

    def _cleanup(self, failed: bool):
        cleanup_wrapper(self._askpass_file)
        self._askpass_file = None
        self._clear_progress()
        if self.process:
            self.process.deleteLater()
            self.process = None
        self.sync_btn.setEnabled(True)
        self._set_status("error" if failed else "idle")
        # flush a last_sync recorded since the last throttled persist, so the
        # final round of a sync/watch session is never lost
        if self.profile.get("last_sync", 0) > self._last_sync_saved:
            self.main.persist()
            self._last_sync_saved = self.profile["last_sync"]
