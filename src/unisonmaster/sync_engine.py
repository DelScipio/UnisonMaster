"""Sync engine: owns the unison QProcess, the watch supervisor, the output
parser, and the deletion-guard round state machine.

Split out of ProfileRow so the delicate sync machinery has no widget code in
it and can be reasoned about (and tested) on its own. The engine drives the
card through a small *view* interface — the ProfileRow methods it calls for
every UI/dialog side-effect:

    display_name() -> str
    _set_status(state)              status dot + state label
    _set_activity(text)             per-file activity label
    show_progress(pct, detail)      progress bar (running)
    hide_progress()                 progress bar (cleared)
    current_state() -> str          the card's rendered state
    is_watch_on() -> bool           the Watch toggle
    set_watch_on(bool)              flip the Watch toggle
    set_sync_enabled(bool)          enable/disable the Sync button
    on_pending_changed()            rebuild the deletion badge
    request_deletions_prompt()      open the held-deletions dialog
    request_hostkey_fix()           offer the known_hosts cleanup
    request_wipe_recovery()         offer emptied-replica recovery

Logging, status-bar progress, and profile persistence go straight to `main`
(log / report_progress / persist), exactly as ProfileRow did.
"""

import re
import time

from PySide6.QtCore import QObject, QProcess, QTimer

from .config import POLL_INTERVAL_SEC
from .deletion_guard import (
    deletion_direction, is_replica_wipe, skipped_deletion_path,
)
from .status_text import transfer_activity
from .unison_cmd import (
    cleanup_wrapper, common_args, deletion_guard_args, prepare_unison_process, roots,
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


class SyncEngine(QObject):
    """Supervises one folder pair's unison process for its ProfileRow view."""

    def __init__(self, view, main, profile: dict):
        super().__init__()
        self.view = view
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

        # single supervisor timer: rescheduling replaces any pending retry,
        # so a watch can never spawn two concurrent restart loops
        self._retry_timer = QTimer(self)
        self._retry_timer.setSingleShot(True)
        self._retry_timer.timeout.connect(self._restart_watch)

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
            self.main.log(f"[{self.view.display_name()}] a process is already running.")
            self.view.set_watch_on(watch)
            return

        proc, wrapper, extra = prepare_unison_process(self, self.profile)
        args = self._unison_args(watch) + extra
        self._askpass_file = wrapper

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
        self.view._set_status("connect")
        self.view.set_sync_enabled(False)
        self._retry_timer.stop()  # this start supersedes any pending retry
        self.main.log(f"$ unison {' '.join(args)}")
        proc.start("unison", args)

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
            self.view._set_activity(f"Checking {s[2:]}")
            return
        if "Connected [" in s:
            self.view._set_status("running")  # connection is up, scanning/syncing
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
                    self.view._set_status("watching")
            return
        if "Nothing to do" in s:
            self._clear_progress()
            if self._last_watch and self.process:
                self.view._set_status("watching")
                return  # idle poll round, don't repeat this every 30 s
            self.main.log(line, raw=True)
            return
        if "Synchronization complete" in s:
            self._clear_progress()
            if self._last_watch and self.process:
                self.view._set_status("watching")  # poll round done, watch is live
        if s.startswith("[END] "):
            self._activity_file = s.removeprefix("[END] ")
            self.view._set_activity(self._activity_file)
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
        self.view.on_pending_changed()
        if self._pending_deletions - self._prompted_deletions:
            self._prompted_deletions |= self._pending_deletions
            self.view.request_deletions_prompt()
        # displayed timestamp is always fresh; disk write at most once a minute
        # (polling watch ends a round every 30 s), tracked against the last
        # value actually persisted so a steady 30 s cadence still saves hourly
        self.profile["last_sync"] = time.time()
        if self.profile["last_sync"] - self._last_sync_saved >= 60:
            self.main.persist()
            self._last_sync_saved = self.profile["last_sync"]
        return bool(this_round)

    def deletions_handled(self, rels: list[str]):
        """Called (via the row) by DeletionsDialog after an apply/restore run."""
        handled = set(rels)
        self._pending_deletions = {
            item for item in self._pending_deletions if item[0] not in handled
        }
        self._prompted_deletions = {
            item for item in self._prompted_deletions if item[0] not in handled
        }
        self.view.on_pending_changed()

    # ---------- progress ----------

    def _report_progress(self, pct: int, detail: str):
        self._pct = pct
        self.view._set_activity(transfer_activity(self._activity_file, detail))
        self.view.show_progress(pct, detail)
        self.main.report_progress(self.view, pct, detail)

    def _clear_progress(self):
        self._pct = None
        self._activity_file = None
        self.view._set_activity("")
        self.view.hide_progress()
        self.main.report_progress(self.view, None, "")

    # ---------- process lifecycle ----------

    def stop(self):
        self._stopping = True
        self._retry_timer.stop()
        if self.process:
            self.process.terminate()
            if not self.process.waitForFinished(3000):
                self.process.kill()
        elif self.view.current_state() == "retry":
            # cancelled during the retry wait: nothing left to finish and
            # flip the status back, or the card would show "retry" forever
            self.view._set_status("idle")

    def _on_error(self, error: QProcess.ProcessError):
        if error == QProcess.ProcessError.FailedToStart:
            self.main.log("ERROR: could not run 'unison'. Is it installed?")
            self._cleanup(failed=True)
            self.view.set_watch_on(False)

    def _on_finished(self, code: int, _status):
        if self._line_buf:
            self._handle_line(self._line_buf)
            self._line_buf = ""
        self.main.log(f"[{self.view.display_name()}] unison exited (code {code}).")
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
            self.view.set_watch_on(False)
            self.view.request_hostkey_fix()
            return

        if code != 0 and is_replica_wipe(tail):
            # retrying would abort the same way forever: stop the watch and
            # let the user decide what to do with the emptied replica
            self.view.set_watch_on(False)
            self._stopping = True
            self.view.request_wipe_recovery()
            return

        if not (was_watch and self.view.is_watch_on() and not self._stopping):
            if was_watch:
                self.view.set_watch_on(False)
            return

        # daemon mode: the watch must stay alive while the button is on
        if "No file monitoring helper program found" in tail and not self._poll_fallback:
            self._poll_fallback = True
            self.main.log(
                "WARNING: 'unison-fsmonitor' is missing (on the server or locally), so instant "
                "watch mode is unavailable. Falling back to polling every "
                f"{POLL_INTERVAL_SEC} s. For instant watching, install unison "
                "(with unison-fsmonitor) on both sides."
            )
            self._start_unison(watch=True)
            return

        ran = time.monotonic() - self._start_time
        delay = 5 if ran > 120 else self._restart_delay
        self._restart_delay = 5 if ran > 120 else min(self._restart_delay * 2, 60)
        self.main.log(f"[{self.view.display_name()}] watch interrupted; retrying in {delay} s…")
        self._retry_secs = delay
        self.view._set_status("retry")
        self._retry_timer.start(delay * 1000)

    def _restart_watch(self):
        if self._stopping or not self.view.is_watch_on():
            self.view._set_status("idle")
            return
        if self.process:  # a manual Sync is running; wait for it to finish
            self._retry_timer.start(10_000)
            return
        self._start_unison(watch=True)

    def _cleanup(self, failed: bool):
        cleanup_wrapper(self._askpass_file)
        self._askpass_file = None
        self._clear_progress()
        if self.process:
            self.process.deleteLater()
            self.process = None
        self.view.set_sync_enabled(True)
        self.view._set_status("error" if failed else "idle")
        # flush a last_sync recorded since the last throttled persist, so the
        # final round of a sync/watch session is never lost
        if self.profile.get("last_sync", 0) > self._last_sync_saved:
            self.main.persist()
            self._last_sync_saved = self.profile["last_sync"]
