"""Conflict inspection and resolution dialog.

Scans a folder pair with a non-destructive interactive unison run
(list changes, then quit without propagating), shows the files changed on
both sides with their modification times, and resolves them per file or in
bulk by re-running unison with -force and -path.
"""

import os
import re
import shlex
from datetime import datetime
from html import escape
from pathlib import PurePosixPath

from PySide6.QtCore import QProcess, Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

from .config import load_settings
from .deletion_guard import MAX_CARDS, path_batches, restore_args, run_unison_job, stop_job
from .log_model import fatal_reason
from .unison_cmd import (
    backup_args, backup_dir, cleanup_wrapper, common_args, deletion_guard_args, escape_pattern,
    prepare_unison_process, process_env_and_sshcmd, roots, ssh_base_options,
)

# One line of the listing the "L" command prints, all columns fixed-width:
#   "  changed  <-?-> deleted    some/path  "
# The first one shares its line with the prompt ("… [] L  changed  <-?-> …").
# Matching the exact columns matters: a path may itself contain "[x]" or
# "<-?->", and a truncated path would be resolved as a different file.
_CONFLICT_RE = re.compile(r"^(?:.*\] L)?  (.{8}) <-[?M]-> (.{8})   (.+)  $")


def parse_conflicts(out: str) -> dict[str, tuple[str, str]]:
    """{path: (what happened locally, … on the server)} from a scan."""
    found: dict[str, tuple[str, str]] = {}
    for line in re.split(r"[\r\n]+", out):
        m = _CONFLICT_RE.match(line)
        if m:
            found[m.group(3)] = (m.group(1).strip(), m.group(2).strip())
    return found


def settle_dates_args(profile: dict, dates: list[str], others: list[str]) -> list[str]:
    """Give the files in dates, with the same content on both sides, the newer
    date and permissions. Nothing else is looked at, except what is inside a
    folder among them: the real conflicts there (others) are left out. A file
    edited meanwhile keeps its newer version, and the other is backed up."""
    args = (roots(profile) + ["-batch", "-auto"] + deletion_guard_args(profile)
            + common_args(profile) + ["-prefer", "newer"] + backup_args(profile))
    chosen = set(dates)
    for rel in others:
        if any(str(folder) in chosen for folder in PurePosixPath(rel).parents):
            args += ["-ignore", "Path " + escape_pattern(rel)]
    for rel in dates:
        args += ["-path", rel]
    return args


def _fmt_time(ts: float | None) -> str:
    if ts is None:
        return "—"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


class ConflictsDialog(QDialog):
    """Lists conflicting files and lets the user pick a direction for each."""

    def __init__(self, row):
        super().__init__(row)
        self.row = row
        self.profile = row.profile
        self.main = row.main
        self.conflicts: dict[str, dict] = {}   # rel path -> details
        self._widgets: dict[str, dict] = {}
        self._full_to_rel: dict[str, str] = {}
        self._jobs: list[list[str]] = []       # unison runs still to do
        self._resolving = ""                   # what they do, for the info line
        self._closing = False
        self._scan_proc: QProcess | None = None
        self._stat_proc: QProcess | None = None
        self._apply_proc: QProcess | None = None
        self._wrappers: list[str] = []
        self._scan_out = b""
        self._action_buttons: list[QPushButton] = []

        self.setWindowTitle(f"Conflicts — {row.display_name()}")
        self.resize(780, 500)

        p = self.profile
        head = QLabel(
            f"{p['local']}  ⇄  ssh://{p['user']}@{p['host']}:{p['port']}/{p['remote']}"
        )
        head.setObjectName("subtle")
        head.setWordWrap(True)

        self.info = QLabel("Scanning for conflicts…")

        rescan_btn = QPushButton("Rescan")
        rescan_btn.clicked.connect(self._rescan)
        self.all_local_btn = QPushButton("All local → remote")
        self.all_local_btn.setToolTip("Resolve every conflict keeping the LOCAL version")
        self.all_local_btn.clicked.connect(
            lambda: self._resolve(list(self.conflicts), "local"))
        self.all_remote_btn = QPushButton("All remote → local")
        self.all_remote_btn.setToolTip("Resolve every conflict keeping the REMOTE version")
        self.all_remote_btn.clicked.connect(
            lambda: self._resolve(list(self.conflicts), "remote"))
        self.dates_btn = QPushButton()
        self.dates_btn.setToolTip(
            "These files are identical on both sides except for their date or "
            "permissions. The newer ones are kept; no content is overwritten.")
        self.dates_btn.clicked.connect(self._settle_dates)
        self.dates_btn.hide()
        self._action_buttons += [
            rescan_btn, self.dates_btn, self.all_local_btn, self.all_remote_btn]

        top = QHBoxLayout()
        top.addWidget(self.info)
        top.addStretch()
        top.addWidget(rescan_btn)
        top.addWidget(self.all_local_btn)
        top.addWidget(self.all_remote_btn)

        self.list_layout = QVBoxLayout()
        self.list_layout.setSpacing(8)
        self.list_layout.setContentsMargins(4, 4, 4, 4)
        self.more_label = QLabel()
        self.more_label.setObjectName("subtle")
        self.more_label.setWordWrap(True)
        self.more_label.hide()
        self.list_layout.addWidget(self.more_label)
        self.list_layout.addStretch()
        container = QWidget()
        container.setLayout(self.list_layout)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(container)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        dates_row = QHBoxLayout()
        dates_row.addWidget(self.dates_btn)
        dates_row.addStretch()

        layout.addWidget(head)
        layout.addLayout(top)
        layout.addLayout(dates_row)
        layout.addWidget(scroll)
        layout.addWidget(buttons)

        self._rescan()

    # ---------- scanning ----------

    def _busy(self) -> bool:
        # the stat helper is read-only and can overlap with scan/resolve
        return any(
            proc and proc.state() != QProcess.ProcessState.NotRunning
            for proc in (self._scan_proc, self._apply_proc)
        )

    def _set_actions_enabled(self, enabled: bool):
        for btn in self._action_buttons:
            btn.setEnabled(enabled)
        for w in self._widgets.values():
            for btn in w["buttons"]:
                btn.setEnabled(enabled)
        n = len(self._date_only())
        self.dates_btn.setText(f"Settle {n} date-only difference{'s' if n != 1 else ''}")
        self.dates_btn.setVisible(n > 0)
        has = bool(self.conflicts)
        self.all_local_btn.setEnabled(enabled and has)
        self.all_remote_btn.setEnabled(enabled and has)

    def _clear_list(self):
        for w in self._widgets.values():
            self.list_layout.removeWidget(w["frame"])
            w["frame"].deleteLater()
        self._widgets = {}
        self.conflicts = {}
        self._full_to_rel = {}
        self.more_label.hide()

    def _date_only(self) -> list[str]:
        return [rel for rel, c in self.conflicts.items()
                if c["left"].startswith("props") and c["right"].startswith("props")]

    def _rescan(self):
        if self._busy():
            return
        self._kill_proc(self._stat_proc)
        self._clear_list()
        self.info.setText("Scanning for conflicts…")
        self._set_actions_enabled(False)

        proc, wrapper, extra = prepare_unison_process(self, self.profile)
        if wrapper:
            self._wrappers.append(wrapper)
        args = (roots(self.profile) + ["-ui", "text", "-dumbtty"]
                + common_args(self.profile) + extra)

        self._scan_out = b""
        proc.readyReadStandardOutput.connect(
            lambda: self._collect_scan_output(proc))
        proc.finished.connect(self._scan_finished)
        proc.errorOccurred.connect(
            lambda error: error == QProcess.ProcessError.FailedToStart
            and self._scan_finished(-1, None))
        self._scan_proc = proc
        proc.start("unison", args)

    def _collect_scan_output(self, proc: QProcess):
        self._scan_out += bytes(proc.readAllStandardOutput())
        end = self._scan_out[-60:]  # the listing can run to megabytes
        if end.endswith(b"Press return to continue.[<ret>] "):
            # the note about a pair that was never synced
            proc.write(b"\n")
        elif re.search(rb"\[[^\]\n]*\] $", end):  # the first item's prompt
            # list every pending change tersely, then quit WITHOUT propagating
            proc.write(b"L\nq\n")
            proc.closeWriteChannel()

    def _scan_finished(self, _code: int, _status):
        out = self._scan_out.decode(errors="replace")
        for path, (left, right) in parse_conflicts(out).items():
            try:
                local_time = os.path.getmtime(os.path.join(self.profile["local"], path))
            except OSError:
                local_time = None
            self.conflicts[path] = {
                "left": left or "changed", "right": right or "changed",
                "local_time": local_time, "remote_time": None,
            }

        if not self.conflicts:
            scanned = "Nothing to do" in out or "Reconciling changes" in out
            if scanned and "<-?->" not in out:
                self.info.setText("No conflicts found ✓")
                self.row.engine.conflicts = set()
                self.row.on_pending_changed()
            else:
                self.info.setText("Scan failed — see the log.")
                tail = "\n".join([ln for ln in out.splitlines() if ln.strip()][-12:])
                why = fatal_reason(tail, self.profile, connected="Connected [" in out)
                if why:
                    self.more_label.setText(why)
                    self.more_label.show()
                    self.main.log(f"✕ {why}", level="error")
                elif tail:
                    self.main.log(tail, level="error")
            self._set_actions_enabled(True)
            return

        n = len(self.conflicts)
        self.info.setText(f"{n} conflict{'s' if n != 1 else ''} found")
        self.row.engine.conflicts = set(self.conflicts)
        self.row.on_pending_changed()
        # the ones that need thought first
        order = sorted(self.conflicts, key=set(self._date_only()).__contains__)
        for path in order[:MAX_CARDS]:
            self._add_conflict_row(path)
        if n > MAX_CARDS:
            self.more_label.setText(
                f"… and {n - MAX_CARDS} more. The buttons above act on all of them.")
            self.more_label.show()
        self._set_actions_enabled(True)
        self._fetch_remote_times()

    # ---------- remote mtimes ----------

    def _fetch_remote_times(self):
        p = self.profile
        base = p["remote"].rstrip("/")
        fulls = []
        for rel in self._widgets:
            full = f"{base}/{rel}" if base else rel
            self._full_to_rel[full] = rel
            fulls.append(full)
        cmd = "stat -c '%Y|%n' -- " + " ".join(shlex.quote(f) for f in fulls)

        env, _extra, wrapper = process_env_and_sshcmd(p)
        if wrapper:
            self._wrappers.append(wrapper)
        program = wrapper or "ssh"
        args = (["-p", str(p["port"])] + ssh_base_options(load_settings())
                + [f"{p['user']}@{p['host']}", cmd])

        proc = QProcess(self)
        proc.setProcessEnvironment(env)
        proc.finished.connect(lambda *_: self._stat_finished(proc))
        self._stat_proc = proc
        proc.start(program, args)

    def _stat_finished(self, proc: QProcess):
        out = bytes(proc.readAllStandardOutput()).decode(errors="replace")
        for line in out.splitlines():
            epoch, sep, full = line.partition("|")
            if not sep:
                continue
            try:
                ts = int(epoch.strip())
            except ValueError:
                continue
            rel = self._full_to_rel.get(full)
            if rel and rel in self.conflicts:
                self.conflicts[rel]["remote_time"] = ts
                self._refresh_times(rel)

    # ---------- list rows ----------

    def _add_conflict_row(self, rel: str):
        frame = QFrame()
        frame.setObjectName("card")

        path_label = QLabel(f"<b>{escape(rel)}</b>")
        path_label.setWordWrap(True)
        times_label = QLabel()
        times_label.setWordWrap(True)

        local_btn = QPushButton("Local → remote")
        local_btn.setToolTip("Keep the LOCAL version (upload it to the server)")
        remote_btn = QPushButton("Remote → local")
        remote_btn.setToolTip("Keep the REMOTE version (download it from the server)")
        if self.conflicts[rel]["left"] == "deleted":
            local_btn.setText("Delete on server")
            local_btn.setToolTip("It was deleted locally: delete the server's copy too")
        if self.conflicts[rel]["right"] == "deleted":
            remote_btn.setText("Delete locally")
            remote_btn.setToolTip("It was deleted on the server: delete the local copy too")
        local_btn.clicked.connect(lambda _=False, r=rel: self._resolve([r], "local"))
        remote_btn.clicked.connect(lambda _=False, r=rel: self._resolve([r], "remote"))

        row = QHBoxLayout()
        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        text_col.addWidget(path_label)
        text_col.addWidget(times_label)
        row.addLayout(text_col, 1)
        row.addWidget(local_btn)
        row.addWidget(remote_btn)

        layout = QVBoxLayout(frame)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.addLayout(row)

        self._widgets[rel] = {
            "frame": frame, "times": times_label, "buttons": (local_btn, remote_btn),
        }
        self.list_layout.insertWidget(self.list_layout.count() - 2, frame)
        self._refresh_times(rel)

    def _refresh_times(self, rel: str):
        c = self.conflicts[rel]
        lt, rt = c["local_time"], c["remote_time"]
        # with one time missing (no answer yet, or deleted) neither is "newer"
        known = lt is not None and rt is not None
        newer_local = known and lt > rt
        newer_remote = known and rt > lt

        def side(label: str, status: str, ts: float | None, newer: bool) -> str:
            color = "#6fcf7f" if newer else "#c8d0da"
            mark = " (newer)" if newer else ""
            if status.startswith("props"):
                status = "date or permissions only"
            return (f'<span style="color:#8b93a1;">{label}: {escape(status)} · </span>'
                    f'<span style="color:{color};">{_fmt_time(ts)}{mark}</span>')

        self._widgets[rel]["times"].setText(
            side("local", c["left"], lt, newer_local)
            + '<span style="color:#5c6570;">&nbsp;&nbsp;|&nbsp;&nbsp;</span>'
            + side("remote", c["right"], rt, newer_remote)
        )

    # ---------- resolution ----------

    def _resolve(self, paths: list[str], direction: str):
        if not paths or self._busy():
            return
        arrow = "local → remote" if direction == "local" else "remote → local"
        if len(paths) > 1:
            loser = "server" if direction == "local" else "local"
            if QMessageBox.warning(
                self, "Resolve all conflicts?",
                f"Replace the {loser} version of {len(paths)} files ({arrow})?\n\n"
                "Files deleted on the side you keep are deleted on the other one too. "
                "A copy of each replaced or deleted version is kept on its side, in "
                f"~/{backup_dir(self.profile)}.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            ) != QMessageBox.StandardButton.Yes:
                return
        n = len(paths)
        lost_side = "remote" if direction == "local" else "local"
        self._run_jobs(
            f"Resolving {n} file{'s' if n != 1 else ''} ({arrow})",
            [restore_args(self.profile, lost_side, some) for some in path_batches(paths)])

    def _settle_dates(self):
        if self._busy():
            return
        dates = self._date_only()
        others = list(self.conflicts.keys() - set(dates))
        self._run_jobs(f"Settling {len(dates)} date-only differences",
                       [settle_dates_args(self.profile, some, others)
                        for some in path_batches(dates)])

    def _run_jobs(self, what: str, jobs: list[list[str]]):
        self._resolving, self._jobs = what, jobs
        self._set_actions_enabled(False)
        self.main.log(f"[{self.row.display_name()}] {what[0].lower()}{what[1:]}.")
        self._next_job()

    def _next_job(self):
        left = len(self._jobs)
        self.info.setText(f"{self._resolving}…" + (f" {left} steps left" if left > 1 else ""))
        self._apply_proc = run_unison_job(
            self, self.profile, self.main, self._jobs.pop(0), self._job_done)

    def _job_done(self, code: int):
        self._apply_proc = None
        name = self.row.display_name()
        if code not in (0, 1):  # 1 = the rest went fine, something was skipped
            self.main.log(f"[{name}] conflict resolution failed (code {code}).", level="error")
            self._jobs = []
        if self._closing:
            return
        if self._jobs:
            self._next_job()
            return
        self.main.log(f"[{name}] conflict resolution finished.")
        self._rescan()

    # ---------- lifecycle ----------

    @staticmethod
    def _kill_proc(proc: QProcess | None):
        if proc and proc.state() != QProcess.ProcessState.NotRunning:
            proc.blockSignals(True)
            proc.kill()
            proc.waitForFinished(1000)

    def done(self, result: int):
        self._closing = True
        stop_job(self._apply_proc)
        for proc in (self._scan_proc, self._stat_proc):
            self._kill_proc(proc)
        for wrapper in self._wrappers:
            cleanup_wrapper(wrapper)
        self._wrappers = []
        super().done(result)
