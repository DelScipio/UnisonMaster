"""Deletion guard: parse held deletions and build the reruns that resolve them.

Syncs run with -nodeletion on both roots (see unison_cmd.deletion_guard_args),
so unison never propagates a deletion by itself; it lists each held item as
    skipped: <path> (would delete a file with nodeletion or nodeletionpartial set)
and exits 1, while everything else syncs normally.  A replica whose root was
completely emptied makes unison abort (exit 3, confirmbigdel) before planning
anything.  Verified with unison 2.54.0.
"""

import os
from html import escape

from PySide6.QtCore import QProcess, Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from .log_model import skipped_deletion_path  # re-exported: callers import it from here
from .unison_cmd import backup_args, cleanup_wrapper, common_args, prepare_unison_process, roots

_WIPE_SNIPPET = "has been completely emptied"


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
    """Reruns that settle items the user reviewed.

    -confirmbigdel=false: unison aborts (exit 3, "Unison may delete
    everything below these paths") whenever a -path target is missing on one
    side, whichever way it would be resolved — so without it neither applying
    a deletion nor restoring one works. Every caller either limits the run
    with -path or guards the surviving root with -nodeletion.

    The losing version is kept as a local versioned copy (see backup_args).
    """
    return (roots(profile) + ["-batch", "-auto", "-confirmbigdel=false"]
            + common_args(profile) + backup_args())


def apply_deletion_args(profile: dict, rels: list[str]) -> list[str]:
    """Propagate held deletions: rerun without -nodeletion, limited to rels."""
    args = _base_args(profile)
    for rel in rels:
        args += ["-path", rel]
    return args


def restore_args(profile: dict, direction: str, rels: list[str]) -> list[str]:
    """Make the side that still has rels win. direction names the side that
    LOST them (deletion_direction), so "remote" forces the local root. The
    Conflicts dialog uses it too, to make the side the user picked win."""
    if direction not in ("remote", "local"):
        raise ValueError(f"restore_args: direction must be 'remote' or 'local', got {direction!r}")
    the_roots = roots(profile)
    force = the_roots[0] if direction == "remote" else the_roots[1]
    args = _base_args(profile) + ["-force", force]
    for rel in rels:
        args += ["-path", rel]
    return args


def wipe_recovery_args(profile: dict, survivor_root: str, wiped_root: str) -> list[str]:
    """Re-populate the emptied replica from the surviving one.

    A plain '-force <survivor>' still aborts with the same confirmbigdel
    "completely emptied ... Aborting" error (verified: exit 3). Two flags
    are required together:
      - -confirmbigdel=false lets the (correctly detected) whole-replica
        restore proceed instead of aborting again;
      - -nodeletion <wiped_root> guards the root being restored INTO: if
        the wiped/survivor sides were misdetected (e.g. a "wiped" local
        root that actually still has ignored dotfiles/.git so it wasn't
        really empty), the would-be deletions on the real, intact side are
        held back (exit 1) instead of being destroyed by -confirmbigdel=false.
    Correct-detection case: restore is pure creations into an empty root,
    exits 0, nothing is ever a "deletion" so -nodeletion is a no-op there.
    """
    return _base_args(profile) + ["-force", survivor_root, "-nodeletion", wiped_root]


def wipe_delete_all_args(profile: dict) -> list[str]:
    """One-shot rerun that lets the whole-replica deletion through."""
    return _base_args(profile)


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


def _paths_of(args: list[str]) -> list[str]:
    """The rels a resolution_jobs() invocation covers, recovered from its
    own -path arguments (every job built by resolution_jobs uses -path per
    rel, never a bare whole-tree run)."""
    return [args[i + 1] for i, a in enumerate(args) if a == "-path"]


def run_unison_job(parent, profile: dict, main, args: list[str], on_done):
    """One-shot unison QProcess with the usual env/sshcmd wrapper; logs the
    merged output and calls on_done(exit_code)."""
    proc, wrapper, extra = prepare_unison_process(parent, profile)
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
        # one (args, rels) pair per unison invocation, so a failure partway
        # through a multi-job run (e.g. "Restore all" spanning both
        # directions) still lets already-completed jobs' rels be recognised
        self._jobs: list[tuple[list[str], list[str]]] = []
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
        jobs = resolution_jobs(self.profile, self.deletions, action, rels)
        # pair each job's args back up with the rels it resolves: 'apply' is
        # one job for every rel, 'restore' is one job per surviving side —
        # recover that grouping from the args' own -path list so a failure
        # partway through a multi-job restore still knows which jobs (and
        # therefore which rels) already completed successfully.
        self._jobs = [(args, _paths_of(args)) for args in jobs]
        self._set_buttons_enabled(False)
        verb = "applying" if action == "apply" else "restoring"
        self.info.setText(f"{verb.capitalize()} {len(rels)} item(s)…")
        self.main.log(f"[{self.row.display_name()}] {verb} {len(rels)} held deletion(s).")
        self._next_job(0, [])

    def _next_job(self, code: int, done_rels: list[str]):
        if code != 0:
            self.main.log(
                f"[{self.row.display_name()}] deletion resolution failed (code {code}).",
                level="error")
            # jobs before the failed one already ran to completion (their
            # rels are already folded into done_rels): keep them resolved
            # (same recovery ConflictsDialog._apply_finished gets via its
            # rescan) instead of leaving stale cards visible. The failed
            # job's own rels were never added, so they stay visible.
            self._complete_rels(done_rels)
            self._finish_run()
            return
        if not self._jobs:
            self._complete_rels(done_rels)
            self._finish_run()
            return
        args, rels = self._jobs.pop(0)
        self._proc = run_unison_job(
            self, self.profile, self.main, args,
            lambda job_code, rels=rels: self._job_done(
                job_code, done_rels + rels if job_code == 0 else done_rels))

    def _complete_rels(self, rels: list[str]):
        if not rels:
            return
        for rel in rels:
            self.deletions.pop(rel, None)
            frame = self._widgets.pop(rel, None)
            if frame:
                self.list_layout.removeWidget(frame)
                frame.deleteLater()
        self.row.deletions_handled(rels)

    def _job_done(self, code: int, done_rels: list[str]):
        self._proc = None
        self._next_job(code, done_rels)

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
            # kill + waitForFinished pumps the finished signal synchronously,
            # so _job_done -> _next_job -> _finish_run normally restarts a
            # watch paused by _run; the fallback below covers the timeout
            # path, where that cascade never ran (start_watch no-ops if the
            # cascade already restarted it)
            self._proc.kill()
            self._proc.waitForFinished(1000)
        if self._was_watching:
            self._was_watching = False
            self.row.start_watch()
        super().done(result)


def wipe_recovery_plan(profile: dict, local_empty: bool) -> tuple[str, str, list[str]]:
    """Pure side-detection + arg-building for the "Restore everything"
    action, split out of offer_wipe_recovery so it is testable without a
    QMessageBox. Returns (wiped, survivor_root, restore_args).

    local_empty is the caller's (fallible) detection of whether the local
    root looks wiped; wipe_recovery_args always adds -nodeletion on the
    root being restored INTO, so a misdetection (a "wiped" root that's
    really just ignored-file debris) holds the wrong-direction deletions
    instead of letting -confirmbigdel=false destroy the intact side.
    """
    the_roots = roots(profile)
    wiped, survivor, wiped_root = (
        ("local", the_roots[1], the_roots[0]) if local_empty
        else ("remote", the_roots[0], the_roots[1])
    )
    return wiped, survivor, wipe_recovery_args(profile, survivor, wiped_root)


def offer_wipe_recovery(row):
    """confirmbigdel aborted the sync: one replica root was completely
    emptied.  Figure out which side survived and let the user re-populate
    the emptied one, accept the wipe, or walk away."""
    p = row.profile
    try:
        local_empty = not any(os.scandir(p["local"]))
    except OSError:
        local_empty = True
    wiped, survivor, restore_args = wipe_recovery_plan(p, local_empty)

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
        args = restore_args
        row.main.log(f"[{row.display_name()}] restoring the {wiped} replica from {survivor}.")
    elif clicked is delete_btn:
        confirm = QMessageBox(row)
        confirm.setIcon(QMessageBox.Icon.Critical)
        confirm.setWindowTitle("Delete everything on the other side?")
        confirm.setText("This permanently deletes all files on the surviving side.")
        confirm.setInformativeText("Backups are kept for overwritten files, but a whole-replica delete cannot be fully undone. Type-delete is final.")
        confirm.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        confirm.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if confirm.exec() != QMessageBox.StandardButton.Yes:
            return
        args = wipe_delete_all_args(p)
        row.main.log(f"[{row.display_name()}] accepting the wipe: emptying the other side.")
    else:
        return

    def _done(code: int):
        if code == 0:
            ok, level = "finished", "info"
        elif code == 1:
            # -nodeletion on the restored-into root held some deletions
            # (debris created there after the wipe): the restore itself
            # succeeded, the held items are listed in the log above
            ok, level = "finished (some deletions were held back — see the log)", "warn"
        else:
            ok, level = f"failed (code {code})", "error"
        row.main.log(f"[{row.display_name()}] wipe recovery {ok}.", level=level)

    run_unison_job(row, p, row.main, args, _done)
