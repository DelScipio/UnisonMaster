"""Deletion guard: parse held deletions and build the reruns that resolve them.

Syncs run with -nodeletion on both roots (see unison_cmd.deletion_guard_args),
so unison never propagates a deletion by itself; it lists each held item as
    skipped: <path> (would delete a file with nodeletion or nodeletionpartial set)
and exits 1, while everything else syncs normally.  A replica whose root was
completely emptied makes unison abort (exit 3, confirmbigdel) before planning
anything.  Verified with unison 2.54.0.
"""

import codecs
import os
import re
from html import escape

from PySide6.QtCore import QProcess, Qt, QTimer
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from .log_model import classify, skipped_deletion_path, skipped_path  # re-exported: callers import it from here
from .unison_cmd import (
    backup_args, backup_dir, cleanup_wrapper, common_args, direction, prepare_unison_process,
    roots,
)

_WIPE_SNIPPET = "has been completely emptied"

# more cards than this are slow to build and nobody reads them one by one
MAX_CARDS = 200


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

    The losing version is kept in that side's backup_dir().
    """
    return (roots(profile) + ["-batch", "-auto", "-confirmbigdel=false"]
            + common_args(profile) + backup_args(profile))


def apply_deletion_args(profile: dict, rels: list[str]) -> list[str]:
    """Propagate held deletions: rerun without -nodeletion, limited to rels."""
    args = _base_args(profile)
    for rel in rels:
        args += ["-path", rel]
    return args


def restore_args(profile: dict, direction: str, rels: list[str],
                 only_missing: bool = False) -> list[str]:
    """Make the side that still has rels win. direction names the side that
    LOST them, so "remote" forces the local root. The Conflicts dialog uses it
    too, to make the side the user picked win.

    only_missing brings back what is gone and touches nothing else: whatever
    was created there since the deletion was held back is skipped (exit 1)."""
    if direction not in ("remote", "local"):
        raise ValueError(f"restore_args: direction must be 'remote' or 'local', got {direction!r}")
    the_roots = roots(profile)
    force, lost = the_roots if direction == "remote" else reversed(the_roots)
    args = _base_args(profile) + ["-force", force]
    if only_missing:
        args += ["-noupdate", lost, "-nodeletion", lost]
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
    profile: dict, deletions: dict[str, str], action: str, rels: list[str],
    replaced: set[str] = frozenset(),
) -> list[list[str]]:
    """Unison invocations resolving rels: 'restore' needs one per surviving
    side (-force must name a single root), and very long lists are split.
    replaced holds the rels that something else took the place of: bringing
    those back has to remove it."""
    if action == "apply":
        return [apply_deletion_args(profile, some) for some in path_batches(rels)]
    groups: dict[tuple[str, bool], list[str]] = {}
    for rel in rels:
        groups.setdefault((deletions[rel], rel not in replaced), []).append(rel)
    return [restore_args(profile, d, some, only_missing)
            for (d, only_missing), rs in groups.items() for some in path_batches(rs)]


def path_batches(rels: list[str]) -> list[list[str]]:
    """rels split so that each batch fits on a command line (the kernel
    allows about 2 MB) and shows progress: unison handles only some 60 -path
    arguments a second."""
    return [rels[i:i + 500] for i in range(0, len(rels), 500)]


def _paths_of(args: list[str]) -> list[str]:
    """The rels a resolution_jobs() invocation covers, recovered from its
    own -path arguments (every job built by resolution_jobs uses -path per
    rel, never a bare whole-tree run)."""
    return [args[i + 1] for i, a in enumerate(args) if a == "-path"]


def run_unison_job(parent, profile: dict, main, args: list[str], on_done):
    """One-shot unison QProcess with the usual env/sshcmd wrapper; logs what
    it did and calls on_done(exit_code), -1 if it could not even start. The
    items unison skipped end up in the returned process's "skipped" property."""
    proc, wrapper, extra = prepare_unison_process(parent, profile)
    pair = profile.get("name") or os.path.basename(profile["local"].rstrip("/"))
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    rest = ""

    def _output():
        nonlocal rest
        *lines, rest = re.split(
            r"[\r\n]+", rest + decoder.decode(bytes(proc.readAllStandardOutput())))
        for line in lines:
            path = skipped_deletion_path(line) or skipped_path(line)
            if path is not None:
                proc.setProperty("skipped", [*(proc.property("skipped") or []), path])
            result = classify(line)
            if result:
                main.log_event(pair, *result)

    def _finished(code: int, _status):
        cleanup_wrapper(wrapper)
        proc.deleteLater()
        on_done(code)

    def _error(error):
        if error == QProcess.ProcessError.FailedToStart:  # finished never comes
            main.log_event(pair, "error", f"✕ Could not run unison: {proc.errorString()}")
            # later: this can fire inside start(), before the caller has proc
            QTimer.singleShot(0, lambda: _finished(-1, None))

    proc.readyReadStandardOutput.connect(_output)
    proc.finished.connect(_finished)
    proc.errorOccurred.connect(_error)
    proc.start("unison", args + extra)
    return proc


def stop_job(proc: QProcess | None):
    """End a one-shot unison, giving it time to remove its partial copies."""
    if proc and proc.state() != QProcess.ProcessState.NotRunning:
        proc.terminate()
        if not proc.waitForFinished(10_000):
            proc.kill()
            proc.waitForFinished(1000)


class DeletionsDialog(QDialog):
    """Held deletions: apply to the other side, restore, or postpone."""

    def __init__(self, row, deletions: dict[str, str], replaced: set[str] = frozenset()):
        super().__init__(row)
        self.replaced = set(replaced)         # rels that something else took the place of
        self._cancelled = False               # Stop all ended the run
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
        apply_all.clicked.connect(self._apply_all)
        restore_all = QPushButton("Restore all")
        restore_all.setToolTip("Copy every held item back from the side that still has it")
        restore_all.clicked.connect(lambda: self._run("restore", self._plain()))
        self._buttons += [apply_all, restore_all]

        top = QHBoxLayout()
        top.addWidget(self.info)
        top.addStretch()
        top.addWidget(restore_all)
        top.addWidget(apply_all)

        self.list_layout = QVBoxLayout()
        self.list_layout.setSpacing(8)
        self.list_layout.setContentsMargins(4, 4, 4, 4)
        self.more_label = QLabel()
        self.more_label.setObjectName("subtle")
        self.list_layout.addWidget(self.more_label)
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

        self._fill_cards()
        self._refresh_info()

    # ---------- cards ----------

    def add_deletions(self, deletions: dict[str, str], replaced: set[str] = frozenset()):
        """Deletions held back since the dialog was opened."""
        self.deletions.update(deletions)
        self.replaced = (self.replaced - deletions.keys()) | set(replaced)
        self._fill_cards()
        if not self._proc:
            self._refresh_info()

    def _plain(self) -> list[str]:
        """What the buttons for everything act on. Something that was replaced
        still holds the only copy of the original on the other side, so it is
        decided one by one."""
        return [rel for rel in self.deletions if rel not in self.replaced]

    def _fill_cards(self):
        for rel in sorted(self.deletions, key=lambda rel: rel not in self.replaced):
            if len(self._widgets) >= MAX_CARDS:
                break
            if rel not in self._widgets:
                self._add_card(rel)
        hidden = len(self.deletions) - len(self._widgets)
        self.more_label.setText(
            f"… and {hidden} more. The buttons above act on all of them.")
        self.more_label.setVisible(hidden > 0)

    def _add_card(self, rel: str):
        frame = QFrame()
        frame.setObjectName("card")
        direction = self.deletions[rel]
        side = "deleted on the server" if direction == "remote" else "deleted locally"
        survivor = "local copy" if direction == "remote" else "server copy"
        if rel in self.replaced:
            side = ("replaced by a link, a file or a folder "
                    + ("on the server" if direction == "remote" else "on this computer")
                    + "; the original is still on the other side")

        label = QLabel(f"<b>{escape(rel)}</b><br>"
                       f'<span style="color:#8b93a1;">{side}</span>')
        label.setWordWrap(True)

        apply_btn = QPushButton("Apply deletion")
        apply_btn.setToolTip(f"Delete the {survivor} too")
        restore_btn = QPushButton("Restore")
        restore_btn.setToolTip(f"Copy the {survivor} back to the other side" + (
            ", in place of what replaced it" if rel in self.replaced else ""))
        apply_btn.clicked.connect(lambda _=False, r=rel: self._run("apply", [r]))
        restore_btn.clicked.connect(lambda _=False, r=rel: self._restore_one(r))
        self._buttons += [apply_btn, restore_btn]

        hbox = QHBoxLayout(frame)
        hbox.setContentsMargins(12, 8, 12, 8)
        hbox.addWidget(label, 1)
        hbox.addWidget(restore_btn)
        hbox.addWidget(apply_btn)

        self._widgets[rel] = frame
        self.list_layout.insertWidget(self.list_layout.count() - 2, frame)

    def _refresh_info(self):
        n = len(self.deletions)
        one_by_one = n - len(self._plain())
        self.info.setText(f"{n} deletion{'s' if n != 1 else ''} held back" + (
            f", {one_by_one} to decide one by one" if one_by_one else ""))

    def _set_buttons_enabled(self, enabled: bool):
        for btn in self._buttons:
            btn.setEnabled(enabled)

    # ---------- resolution ----------

    def _apply_all(self):
        rels = self._plain()
        n = len(rels)
        if rels and QMessageBox.warning(
            self, "Apply all deletions?",
            f"Delete {n} item{'s' if n != 1 else ''} from the side that still has "
            f"them?\n\nA copy of each one is kept there, in ~/{backup_dir(self.profile)}.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) == QMessageBox.StandardButton.Yes:
            self._run("apply", rels)

    def _restore_one(self, rel: str):
        side = "the server" if self.deletions[rel] == "remote" else "this computer"
        if rel not in self.replaced or QMessageBox.warning(
            self, "Replace what is there now?",
            f"Something else has taken the place of “{rel}” on {side}. Restoring puts the "
            "original back in its place.\n\nA copy of what is there now is kept on that "
            f"side, in ~/{backup_dir(self.profile)}.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) == QMessageBox.StandardButton.Yes:
            self._run("restore", [rel])

    def _run(self, action: str, rels: list[str]):
        if self._proc or not rels:
            return
        watching = self.row.watch_btn.isChecked()
        if self.row.engine.is_held() or (self.row.engine.is_busy() and not watching):
            QMessageBox.information(
                self, "Sync in progress",
                "This pair is syncing right now. Try again when it is done.")
            return
        # two unisons on the same replicas collide: pause an active watch
        # and keep everything else off the pair for the rerun
        self._cancelled = False
        self._was_watching = watching
        if watching:
            self.row.stop_watch()
            self.row.engine.wait_stopped()
        self.row.engine.hold()
        jobs = resolution_jobs(self.profile, self.deletions, action, rels, self.replaced)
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
            how, level = (("stopped", "warn") if self._cancelled
                          else (f"failed (code {code})", "error"))
            self.main.log(
                f"[{self.row.display_name()}] deletion resolution {how}.", level=level)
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
            lambda job_code, rels=rels: self._job_done(job_code, done_rels, rels))

    def _complete_rels(self, rels: list[str]):
        if not rels:
            return
        for rel in rels:
            self.deletions.pop(rel, None)
            frame = self._widgets.pop(rel, None)
            if frame:
                gone = frame.findChildren(QPushButton)
                self._buttons = [b for b in self._buttons if b not in gone]
                self.list_layout.removeWidget(frame)
                frame.deleteLater()
        self.row.deletions_handled(rels)

    def _job_done(self, code: int, done_rels: list[str], rels: list[str]):
        skipped = (self._proc.property("skipped") if self._proc else None) or []
        self._proc = None
        if code == 1 and skipped:
            # not a failure: these changed since the deletion was held back, so
            # they are no longer what the user decided about
            n = len(skipped)
            self.main.log(
                f"[{self.row.display_name()}] {n} item{'s' if n != 1 else ''} changed in the "
                f"meantime and {'were' if n != 1 else 'was'} left alone, for example "
                f"{skipped[0]}. The next sync shows what is left to decide.", level="warn")
            code = 0
        self._next_job(code, done_rels + rels if code == 0 else done_rels)

    def forget_watch(self):
        """The user stopped the watch: do not put it back after the run."""
        self._was_watching = False

    def cancel(self):
        """Stop all: end the run without blocking, and leave the watch off."""
        self.forget_watch()
        self._cancelled = True
        self._jobs = []
        if self._proc:
            self._proc.terminate()

    def _finish_run(self):
        self._fill_cards()
        self._refresh_info()
        self._set_buttons_enabled(True)
        self.row.engine.release()
        if self._was_watching:
            self._was_watching = False
            self.row.start_watch()
        if not self.deletions:
            self.accept()

    # ---------- lifecycle ----------

    def done(self, result: int):
        # stopping it pumps the finished signal synchronously, so _job_done ->
        # _next_job -> _finish_run normally restarts a watch paused by _run;
        # the fallback below covers a process that would not go away
        stop_job(self._proc)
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


def offer_wipe_recovery(row, resume_watch: bool = False):
    """confirmbigdel aborted the sync: one replica root was completely
    emptied.  Figure out which side survived and let the user re-populate
    the emptied one, accept the wipe, or walk away."""
    p = row.profile
    try:
        local_empty = not any(os.scandir(p["local"]))
    except OSError:
        local_empty = True
    _wiped, _survivor, restore_args = wipe_recovery_plan(p, local_empty)

    here = "this computer"
    there = p["host"]
    lost, alive = (here, there) if local_empty else (there, here)
    box = QMessageBox(row)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("One side is empty — sync stopped")
    box.setText(
        f"The folder of <b>{escape(row.display_name())}</b> on <b>{escape(lost)}</b> is "
        f"empty, but the one on <b>{escape(alive)}</b> still has files."
    )
    box.setInformativeText(
        "Usually the folder was deleted, a drive is not mounted, or a "
        "container was recreated. Nothing has been changed.\n\n"
        f"“Copy everything back” refills {lost} from {alive}. If a drive is just "
        "not mounted, cancel, mount it, and sync again."
    )
    restore_btn = box.addButton("Copy everything back", QMessageBox.ButtonRole.AcceptRole)
    # a one-way copy never deletes, so it does not offer to
    delete_btn = direction(p) == "both" and box.addButton(
        f"Empty {alive} too…", QMessageBox.ButtonRole.DestructiveRole)
    cancel_btn = box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(cancel_btn)
    box.exec()
    clicked = box.clickedButton()
    if clicked is restore_btn:
        args = restore_args
        row.main.log(f"[{row.display_name()}] copying everything back to {lost} from {alive}.")
    elif clicked is delete_btn:
        if QMessageBox.critical(
            row, "Delete every file?",
            f"Delete ALL files of “{row.display_name()}” on {alive}?\n\n"
            f"{p['local'] if alive == here else p['remote']}\n\n"
            f"A copy of each one is kept there, in ~/{backup_dir(p)}.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) != QMessageBox.StandardButton.Yes:
            return
        args = wipe_delete_all_args(p)
        row.main.log(f"[{row.display_name()}] accepting the wipe: emptying {alive}.")
    else:
        return
    if row.engine.is_busy():
        row.main.log(f"[{row.display_name()}] is busy; nothing was changed.", level="warn")
        return

    def _done(code: int):
        row.engine.job = None
        row.engine.release()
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
        if resume_watch and code in (0, 1) and not row.engine.job_cancelled:
            row.start_watch()

    row.engine.hold()
    row.engine.job_cancelled = False
    row.engine.job = run_unison_job(row, p, row.main, args, _done)
