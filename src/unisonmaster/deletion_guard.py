"""Deletion guard: parse held deletions and build the reruns that resolve them.

Syncs run with -nodeletion on both roots (see unison_cmd.deletion_guard_args),
so unison never propagates a deletion by itself; it lists each held item as
    skipped: <path> (would delete a file with nodeletion or nodeletionpartial set)
and exits 1, while everything else syncs normally.  A replica whose root was
completely emptied makes unison abort (exit 3, confirmbigdel) before planning
anything.  Verified with unison 2.54.0.
"""

import os
import re
from html import escape

from PySide6.QtCore import QProcess, Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from .unison_cmd import cleanup_wrapper, common_args, process_env_and_sshcmd, roots

_SKIPPED_DELETE_RE = re.compile(r"^\s*skipped: (.+) \(would delete .*\)\s*$")
_WIPE_SNIPPET = "has been completely emptied"


def skipped_deletion_path(line: str) -> str | None:
    m = _SKIPPED_DELETE_RE.match(line)
    return m.group(1) if m else None


def parse_skipped_deletions(text: str) -> list[str]:
    out: list[str] = []
    for line in text.splitlines():
        path = skipped_deletion_path(line)
        if path is not None and path not in out:
            out.append(path)
    return out


def is_replica_wipe(text: str) -> bool:
    return _WIPE_SNIPPET in text


def deletion_direction(local_root: str, rel: str) -> str:
    """Which side deleted the item: it still exists on the other one."""
    return "remote" if os.path.lexists(os.path.join(local_root, rel)) else "local"


def _base_args(profile: dict) -> list[str]:
    return roots(profile) + ["-batch", "-auto"] + common_args(profile)


def apply_deletion_args(profile: dict, rels: list[str]) -> list[str]:
    """Propagate held deletions: rerun without -nodeletion, limited to rels."""
    args = _base_args(profile)
    for rel in rels:
        args += ["-path", rel]
    return args


def restore_args(profile: dict, direction: str, rels: list[str]) -> list[str]:
    """Copy held items back from the side that still has them."""
    the_roots = roots(profile)
    force = the_roots[0] if direction == "remote" else the_roots[1]
    args = _base_args(profile) + ["-force", force]
    for rel in rels:
        args += ["-path", rel]
    return args


def wipe_recovery_args(profile: dict, survivor_root: str) -> list[str]:
    """Re-populate the emptied replica from the surviving one."""
    return _base_args(profile) + ["-force", survivor_root]


def wipe_delete_all_args(profile: dict) -> list[str]:
    """One-shot rerun that lets the whole-replica deletion through."""
    return roots(profile) + ["-batch", "-auto", "-confirmbigdel=false"] + common_args(profile)


def resolution_jobs(
    profile: dict, deletions: dict[str, str], action: str, rels: list[str]
) -> list[list[str]]:
    """Unison invocations resolving rels: one run for 'apply', one run per
    surviving side for 'restore' (-force must name a single root)."""
    if action == "apply":
        return [apply_deletion_args(profile, rels)]
    by_dir: dict[str, list[str]] = {}
    for rel in rels:
        by_dir.setdefault(deletions[rel], []).append(rel)
    return [restore_args(profile, d, rs) for d, rs in by_dir.items()]


def run_unison_job(parent, profile: dict, main, args: list[str], on_done):
    """One-shot unison QProcess with the usual env/sshcmd wrapper; logs the
    merged output and calls on_done(exit_code)."""
    env, extra, wrapper = process_env_and_sshcmd(profile)
    proc = QProcess(parent)
    proc.setProcessEnvironment(env)
    proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
    proc.readyReadStandardOutput.connect(
        lambda: main.log(
            bytes(proc.readAllStandardOutput()).decode(errors="replace"), raw=True))

    def _finished(code: int, _status):
        cleanup_wrapper(wrapper)
        proc.deleteLater()
        on_done(code)

    proc.finished.connect(_finished)
    proc.start("unison", args + extra)
    return proc


class DeletionsDialog(QDialog):
    """Held deletions: apply to the other side, restore, or postpone."""

    def __init__(self, row, deletions: dict[str, str]):
        super().__init__(row)
        self.row = row
        self.profile = row.profile
        self.main = row.main
        self.deletions = dict(deletions)      # rel -> "remote" | "local"
        self._widgets: dict[str, QFrame] = {}
        self._jobs: list[list[str]] = []
        self._job_rels: list[str] = []
        self._proc: QProcess | None = None
        self._was_watching = False
        self._buttons: list[QPushButton] = []

        self.setWindowTitle(f"Deletions pending — {row.display_name()}")
        self.resize(720, 460)

        p = self.profile
        head = QLabel(
            f"{p['local']}  ⇄  ssh://{p['user']}@{p['host']}:{p['port']}/{p['remote']}"
        )
        head.setObjectName("subtle")
        head.setWordWrap(True)

        self.info = QLabel()
        apply_all = QPushButton("Apply all deletions")
        apply_all.setObjectName("danger")
        apply_all.setToolTip("Delete these items on the surviving side too")
        apply_all.clicked.connect(lambda: self._run("apply", list(self.deletions)))
        restore_all = QPushButton("Restore all")
        restore_all.setToolTip("Copy every held item back from the side that still has it")
        restore_all.clicked.connect(lambda: self._run("restore", list(self.deletions)))
        self._buttons += [apply_all, restore_all]

        top = QHBoxLayout()
        top.addWidget(self.info)
        top.addStretch()
        top.addWidget(restore_all)
        top.addWidget(apply_all)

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

        note = QLabel(
            "Closing keeps everything as it is: unison will keep holding "
            "these deletions back on every sync."
        )
        note.setObjectName("subtle")
        note.setWordWrap(True)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(head)
        layout.addLayout(top)
        layout.addWidget(scroll)
        layout.addWidget(note)
        layout.addWidget(buttons)

        for rel in self.deletions:
            self._add_card(rel)
        self._refresh_info()

    # ---------- cards ----------

    def _add_card(self, rel: str):
        frame = QFrame()
        frame.setObjectName("card")
        direction = self.deletions[rel]
        side = "deleted on the server" if direction == "remote" else "deleted locally"
        survivor = "local copy" if direction == "remote" else "server copy"

        label = QLabel(f"<b>{escape(rel)}</b><br>"
                       f'<span style="color:#8b93a1;">{side}</span>')
        label.setWordWrap(True)

        apply_btn = QPushButton("Apply deletion")
        apply_btn.setToolTip(f"Delete the {survivor} too")
        restore_btn = QPushButton("Restore")
        restore_btn.setToolTip(f"Copy the {survivor} back to the other side")
        apply_btn.clicked.connect(lambda _=False, r=rel: self._run("apply", [r]))
        restore_btn.clicked.connect(lambda _=False, r=rel: self._run("restore", [r]))
        self._buttons += [apply_btn, restore_btn]

        hbox = QHBoxLayout(frame)
        hbox.setContentsMargins(12, 8, 12, 8)
        hbox.addWidget(label, 1)
        hbox.addWidget(restore_btn)
        hbox.addWidget(apply_btn)

        self._widgets[rel] = frame
        self.list_layout.insertWidget(self.list_layout.count() - 1, frame)

    def _refresh_info(self):
        n = len(self.deletions)
        self.info.setText(f"{n} deletion{'s' if n != 1 else ''} held back")

    def _set_buttons_enabled(self, enabled: bool):
        for btn in self._buttons:
            btn.setEnabled(enabled)

    # ---------- resolution ----------

    def _run(self, action: str, rels: list[str]):
        if self._proc or not rels:
            return
        # unison locks the replicas: pause an active watch for the rerun
        self._was_watching = self.row.watch_btn.isChecked()
        if self._was_watching or self.row.process:
            self.row.stop_watch()
        self._jobs = resolution_jobs(self.profile, self.deletions, action, rels)
        self._job_rels = list(rels)
        self._set_buttons_enabled(False)
        verb = "applying" if action == "apply" else "restoring"
        self.info.setText(f"{verb.capitalize()} {len(rels)} item(s)…")
        self.main.log(f"[{self.row.display_name()}] {verb} {len(rels)} held deletion(s).")
        self._next_job(0)

    def _next_job(self, code: int):
        if code != 0:
            self.main.log(
                f"[{self.row.display_name()}] deletion resolution failed (code {code}).")
            self._finish_run()
            return
        if not self._jobs:
            for rel in self._job_rels:
                self.deletions.pop(rel, None)
                frame = self._widgets.pop(rel, None)
                if frame:
                    self.list_layout.removeWidget(frame)
                    frame.deleteLater()
            self.row.deletions_handled(self._job_rels)
            self._finish_run()
            return
        args = self._jobs.pop(0)
        self._proc = run_unison_job(self, self.profile, self.main, args, self._job_done)

    def _job_done(self, code: int):
        self._proc = None
        self._next_job(code)

    def _finish_run(self):
        self._refresh_info()
        self._set_buttons_enabled(True)
        if self._was_watching:
            self._was_watching = False
            self.row.start_watch()
        if not self.deletions:
            self.accept()

    # ---------- lifecycle ----------

    def done(self, result: int):
        if self._proc and self._proc.state() != QProcess.ProcessState.NotRunning:
            self._proc.kill()
            self._proc.waitForFinished(1000)
        super().done(result)


def offer_wipe_recovery(row):
    """confirmbigdel aborted the sync: one replica root was completely
    emptied.  Figure out which side survived and let the user re-populate
    the emptied one, accept the wipe, or walk away."""
    p = row.profile
    try:
        local_empty = not any(os.scandir(p["local"]))
    except OSError:
        local_empty = True
    the_roots = roots(p)
    wiped, survivor = ("local", the_roots[1]) if local_empty else ("remote", the_roots[0])

    box = QMessageBox(row)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("Replica emptied — sync aborted")
    box.setText(
        f"The <b>{wiped}</b> side of <b>{row.display_name()}</b> looks "
        "completely emptied. Unison aborted before touching anything."
    )
    box.setInformativeText(
        "This usually means the folder was deleted, a mount failed, or a "
        "container/volume was recreated. Nothing has been synced.\n\n"
        "You can copy everything back from the surviving side, accept the "
        "wipe and empty the other side too, or do nothing for now."
    )
    restore_btn = box.addButton("Restore everything", QMessageBox.ButtonRole.AcceptRole)
    delete_btn = box.addButton("Delete everything here too", QMessageBox.ButtonRole.DestructiveRole)
    box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(restore_btn)
    box.exec()
    clicked = box.clickedButton()
    if clicked is restore_btn:
        args = wipe_recovery_args(p, survivor)
        row.main.log(f"[{row.display_name()}] restoring the {wiped} replica from {survivor}.")
    elif clicked is delete_btn:
        args = wipe_delete_all_args(p)
        row.main.log(f"[{row.display_name()}] accepting the wipe: emptying the other side.")
    else:
        return

    def _done(code: int):
        ok = "finished" if code == 0 else f"failed (code {code})"
        row.main.log(f"[{row.display_name()}] wipe recovery {ok}.")

    run_unison_job(row, p, row.main, args, _done)
