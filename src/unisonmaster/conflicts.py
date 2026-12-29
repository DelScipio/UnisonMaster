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

from PySide6.QtCore import QProcess, Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

from .config import load_settings
from .unison_cmd import (
    backup_args, cleanup_wrapper, common_args, prepare_unison_process, process_env_and_sshcmd,
    roots, ssh_base_options,
)

_ARROW_RE = re.compile(r"<[-=]\?[-=]>")
_STATUS_WORDS = (
    "new file|new dir|new link|chgd link|props changed|props|changed|deleted|absent|dir"
)
_RIGHT_RE = re.compile(rf"^\s*(?:({_STATUS_WORDS})\s+)?(.*?)\s*$")
_LEFT_RE = re.compile(rf"({_STATUS_WORDS})\s*$")
# dumbtty item prompts ("[]", "[f]", …) share the line with echoed input,
# so lines are split on them and each segment parsed on its own
_PROMPT_RE = re.compile(r"\s*\[[a-zA-Z/<>]*\]\s*")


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
        self._scan_proc: QProcess | None = None
        self._stat_proc: QProcess | None = None
        self._apply_proc: QProcess | None = None
        self._wrappers: list[str] = []
        self._scan_out = ""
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
        self.all_local_btn = QPushButton("All local ➜ remote")
        self.all_local_btn.setToolTip("Resolve every conflict keeping the LOCAL version")
        self.all_local_btn.clicked.connect(
            lambda: self._resolve(list(self.conflicts), "local"))
        self.all_remote_btn = QPushButton("All remote ➜ local")
        self.all_remote_btn.setToolTip("Resolve every conflict keeping the REMOTE version")
        self.all_remote_btn.clicked.connect(
            lambda: self._resolve(list(self.conflicts), "remote"))
        self._action_buttons += [rescan_btn, self.all_local_btn, self.all_remote_btn]

        top = QHBoxLayout()
        top.addWidget(self.info)
        top.addStretch()
        top.addWidget(rescan_btn)
        top.addWidget(self.all_local_btn)
        top.addWidget(self.all_remote_btn)

        self.list_layout = QVBoxLayout()
        self.list_layout.setSpacing(8)
        self.list_layout.setContentsMargins(4, 4, 4, 4)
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
        layout.addWidget(head)
        layout.addLayout(top)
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

        self._scan_out = ""
        proc.readyReadStandardOutput.connect(
            lambda: self._collect_scan_output(proc))
        proc.finished.connect(self._scan_finished)
        self._scan_proc = proc
        proc.start("unison", args)
        # list every pending change tersely, then quit WITHOUT propagating
        proc.write(b"L\nq\n")
        proc.closeWriteChannel()

    def _collect_scan_output(self, proc: QProcess):
        self._scan_out += bytes(proc.readAllStandardOutput()).decode(errors="replace")

    def _scan_finished(self, _code: int, _status):
        out = self._scan_out
        segments = []
        for raw in out.replace("\r", "\n").splitlines():
            segments += _PROMPT_RE.split(raw)
        for seg in segments:
            m = _ARROW_RE.search(seg)
            if not m:
                continue
            left = seg[:m.start()].strip()
            m3 = _LEFT_RE.search(left)
            left = m3.group(1) if m3 else left
            m2 = _RIGHT_RE.match(seg[m.end():])
            right, path = (m2.group(1) or ""), m2.group(2)
            if not path or path in self.conflicts:
                continue
            local_file = os.path.join(self.profile["local"], path)
            try:
                local_time = os.path.getmtime(local_file)
            except OSError:
                local_time = None
            self.conflicts[path] = {
                "left": left or "changed", "right": right or "changed",
                "local_time": local_time, "remote_time": None,
            }

        if not self.conflicts:
            scanned = "Nothing to do" in out or "Reconciling changes" in out
            if scanned:
                self.info.setText("No conflicts found ✓")
            else:
                self.info.setText("Scan failed — see the log.")
                tail = [ln for ln in out.splitlines() if ln.strip()][-12:]
                if tail:
                    self.main.log("\n".join(tail))
            self._set_actions_enabled(True)
            return

        n = len(self.conflicts)
        self.info.setText(f"{n} conflict{'s' if n != 1 else ''} found")
        for path in self.conflicts:
            self._add_conflict_row(path)
        self._set_actions_enabled(True)
        self._fetch_remote_times()

    # ---------- remote mtimes ----------

    def _fetch_remote_times(self):
        p = self.profile
        base = p["remote"].rstrip("/")
        fulls = []
        for rel in self.conflicts:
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

        local_btn = QPushButton("Local ➜ remote")
        local_btn.setToolTip("Keep the LOCAL version (upload it to the server)")
        remote_btn = QPushButton("Remote ➜ local")
        remote_btn.setToolTip("Keep the REMOTE version (download it from the server)")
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
        self.list_layout.insertWidget(self.list_layout.count() - 1, frame)
        self._refresh_times(rel)

    def _refresh_times(self, rel: str):
        c = self.conflicts[rel]
        lt, rt = c["local_time"], c["remote_time"]
        newer_local = lt is not None and (rt is None or lt > rt)
        newer_remote = rt is not None and (lt is None or rt > lt)

        def side(label: str, status: str, ts: float | None, newer: bool) -> str:
            color = "#6fcf7f" if newer else "#c8d0da"
            mark = " (newer)" if newer else ""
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
        if len(paths) > 1:
            arrow = "local ➜ remote" if direction == "local" else "remote ➜ local"
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("Resolve all conflicts?")
            box.setText(f"Overwrite {len(paths)} file(s) ({arrow})?")
            box.setInformativeText("The losing side is kept as a versioned backup, but review the list first.")
            box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(QMessageBox.StandardButton.Cancel)
            if box.exec() != QMessageBox.StandardButton.Yes:
                return
        p = self.profile
        the_roots = roots(p)
        force_root = the_roots[0] if direction == "local" else the_roots[1]
        args = the_roots + ["-batch", "-auto"] + common_args(p) + backup_args() + ["-force", force_root]
        for rel in paths:
            args += ["-path", rel]

        proc, wrapper, extra = prepare_unison_process(self, p)
        if wrapper:
            self._wrappers.append(wrapper)
        args += extra

        arrow = "local ➜ remote" if direction == "local" else "remote ➜ local"
        n = len(paths)
        self.info.setText(f"Resolving {n} file{'s' if n != 1 else ''} ({arrow})…")
        self._set_actions_enabled(False)
        self.main.log(f"[{self.row.display_name()}] resolving {n} conflict(s), {arrow}.")

        proc.readyReadStandardOutput.connect(
            lambda: self.main.log(
                bytes(proc.readAllStandardOutput()).decode(errors="replace"), raw=True))
        proc.finished.connect(self._apply_finished)
        self._apply_proc = proc
        proc.start("unison", args)

    def _apply_finished(self, code: int, _status):
        name = self.row.display_name()
        if code == 0:
            self.main.log(f"[{name}] conflict resolution finished.")
        else:
            self.main.log(f"[{name}] conflict resolution failed (code {code}).", level="error")
        self._rescan()

    # ---------- lifecycle ----------

    @staticmethod
    def _kill_proc(proc: QProcess | None):
        if proc and proc.state() != QProcess.ProcessState.NotRunning:
            try:
                proc.finished.disconnect()
                proc.readyReadStandardOutput.disconnect()
            except (RuntimeError, TypeError):
                pass
            proc.kill()
            proc.waitForFinished(1000)

    def done(self, result: int):
        for proc in (self._scan_proc, self._stat_proc, self._apply_proc):
            self._kill_proc(proc)
        for wrapper in self._wrappers:
            cleanup_wrapper(wrapper)
        self._wrappers = []
        super().done(result)
