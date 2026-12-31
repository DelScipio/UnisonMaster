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
    request_wipe_recovery(resume_watch)  offer emptied-replica recovery

Logging, status-bar progress, and profile persistence go straight to `main`
(log / report_progress / persist), exactly as ProfileRow did.

What unison 2.54 prints for one round, in order (a watch repeats it):

    Looking for changes
      Waiting for changes from server      <- the other side is still scanning
    Reconciling changes
    [BGN]/[END] lines and % progress       <- only if there is work
    Synchronization complete at …  (N items transferred, M skipped, K failed)
      skipped: … / failed: …               <- M + K lines
    or, instead of the last two:  Nothing to do: …

An idle `-repeat watch` then prints nothing at all until something changes,
so a round has to be evaluated on its own last line, not on the next one.
"""

import codecs
import re
import time

from PySide6.QtCore import QObject, QProcess, QTimer

from .config import POLL_INTERVAL_SEC, load_settings
from .deletion_guard import (
    deletion_direction, is_replica_wipe, skipped_deletion_path,
)
from .log_model import (
    FIRST_SYNC, SPINNER_RE, classify, command_summary, fatal_reason, held_change, is_detail,
    offline_reason, progress_of, skipped_conflict_path, summary_counts,
)
from .status_text import transfer_activity
from .unison_cmd import (
    build_argv, cleanup_wrapper, direction, peer, preflight, prepare_unison_process,
)

# unison removes its partial copies when asked to stop; killing it leaves
# .unison.*.unison.tmp folders behind, so give it time
STOP_GRACE_MS = 15_000

# skipped items logged per round; the badges and dialogs list them all
_MAX_SKIP_LINES = 20


class SyncEngine(QObject):
    """Supervises one folder pair's unison process for its ProfileRow view."""

    program = "unison"
    poll_secs = POLL_INTERVAL_SEC  # between rounds when nothing announces changes

    def __init__(self, view, main, profile: dict):
        super().__init__()
        self.view = view
        self.main = main
        self.profile = profile
        self.process: QProcess | None = None
        self._askpass_file: str | None = None
        self._output_tail = ""
        self._line_buf = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._last_watch = False
        self._stopping = False          # the user stopped the watch on purpose
        self._asked_to_stop = False     # stop() was called on this very process
        self._poll_fallback = False     # no remote fsmonitor: periodic polling
        self._restart_delay = 5         # auto-restart backoff (seconds)
        self._start_time = 0.0
        self._round_start_time = 0.0    # reset at each round boundary; see _emit
        self._pct: int | None = None    # last transfer percentage this run
        self._activity_file: str | None = None  # last per-file action line
        self._retry_secs = 0            # delay shown by the retry label
        self._last_sync_saved = 0.0     # last_sync value most recently persisted to disk
        self._connected = False         # this run got through to the server
        self._offline = False           # server unreachable, retrying quietly
        self._held_log: list[tuple[str, str]] = []  # see _emit
        self._closed = False            # the app is quitting
        self._on_hold = False           # a dialog is using the replicas
        self.job: QProcess | None = None  # one-shot unison run by such a dialog
        self.job_cancelled = False      # the user stopped it
        # round bookkeeping, see the transcript at the top of this module
        self._round_open = False        # something happened since the last evaluation
        self._full_scan = True          # this round lists everything pending
        self._details_left = 0          # skipped:/failed: lines still to come
        self._summary = ""              # summary line, logged after its details
        self._round_failed = False
        self._only_skips = False        # the last round's exit 1 is harmless
        self._new_skips = 0
        self._extras = 0
        self._logged_skips: set[str] = set()
        self._round_skips: set[str] = set()
        self._held_conflicts: list[str] = []
        self.conflicts: set[str] = set()
        # deletion guard: skipped paths seen this round / currently pending /
        # already shown to the user (auto-open only on NEW entries)
        self._held_deletions: list[str] = []
        self._held_changes: dict[str, tuple[str, str]] = {}  # see held_change()
        self.replaced: set[str] = set()  # pending: not deleted, but e.g. now a link
        self._pending_deletions: set[tuple[str, str]] = set()
        self._prompted_deletions: set[tuple[str, str]] = set()

        # single supervisor timer: rescheduling replaces any pending retry,
        # so a watch can never spawn two concurrent restart loops
        self._retry_timer = QTimer(self)
        self._retry_timer.setSingleShot(True)
        self._retry_timer.timeout.connect(self._restart_watch)

        self._kill_timer = QTimer(self)
        self._kill_timer.setSingleShot(True)
        self._kill_timer.timeout.connect(lambda: self.process and self.process.kill())

        # a big tree is scanned for minutes in which unison may print nothing:
        # a running clock shows it is alive
        self._scan_text = ""
        self._scan_timer = QTimer(self)
        self._scan_timer.setInterval(1000)
        self._scan_timer.timeout.connect(self._show_scan_time)

    # ---------- unison ----------

    def _start_process(self, proc: QProcess, args: list[str]):
        """Isolated so tests can drive _start_unison without spawning unison."""
        proc.start(self.program, args)

    def _prepare(self, watch: bool) -> tuple[str | None, QProcess | None, list[str]]:
        """(why it cannot start, or None; the process; its arguments)"""
        problem = preflight(self.profile)
        if problem:
            return problem, None, []
        args = build_argv(self.profile, watch=watch, poll_fallback=self._poll_fallback)
        proc, self._askpass_file, extra = prepare_unison_process(self, self.profile)
        return None, proc, args + extra

    def _announce(self, watch: bool):
        # retries while the server is off stay silent, on the card and in the log
        if not self._offline:
            self.view._set_status("connect")
            self.main.log_event(self.view.display_name(), "info", command_summary(
                self.profile,
                watch=watch,
                guard=load_settings()["deletion_guard"],
            ))

    def _start_unison(self, watch: bool):
        if self._closed:
            return
        if self.process or self._on_hold:
            # a watch asked for now starts when the current work is done
            self.main.log_event(
                self.view.display_name(), "warn",
                "This pair is busy; the watch starts when it is done." if watch
                else "This pair is busy; try again when it is done.")
            return
        try:
            problem, proc, args = self._prepare(watch)
        except OSError as exc:  # no room or permission for the helper files
            problem = str(exc)
        if problem:
            self._fail(problem)
            return

        proc.readyReadStandardOutput.connect(lambda: self._on_output(proc))
        proc.finished.connect(self._on_finished)
        proc.errorOccurred.connect(self._on_error)

        self._output_tail = ""
        self._line_buf = ""
        self._decoder.reset()
        self._held_deletions = []
        self._held_changes = {}
        self._held_conflicts = []
        self._held_log = []
        self._connected = False
        self._round_open = False
        self._full_scan = True
        self._details_left = 0
        self._summary = ""
        self._new_skips = self._extras = 0
        self._round_skips = set()
        if not watch:
            self._logged_skips = set()
        self._last_watch = watch
        self._stopping = self._asked_to_stop = False
        self._start_time = time.monotonic()
        self._round_start_time = self._start_time
        self._pct = None
        self.process = proc
        self.view.set_sync_enabled(False)
        self._retry_timer.stop()  # this start supersedes any pending retry
        self._announce(watch)
        self._start_process(proc, args)

    def _on_output(self, proc: QProcess):
        # incremental: a read may end in the middle of a multi-byte character
        text = self._decoder.decode(bytes(proc.readAllStandardOutput()))
        self._output_tail = (self._output_tail + text)[-4000:]
        # progress lines are rewritten in place with \r, so split on both
        parts = re.split(r"\r\n|\r|\n", self._line_buf + text)
        self._line_buf = parts.pop()
        for line in parts:
            self._handle_line(line)

    def _handle_line(self, line: str):
        progress = progress_of(line)
        if progress:
            self._report_progress(*progress)
            return
        change = held_change(line)
        if change:
            self._held_changes[change[0]] = change[1:]
        s = line.strip()
        if not s:
            return
        if s.split() == ["local", "remote"]:  # reconcile column header
            return
        if SPINNER_RE.match(s):
            self._scanning(f"Checking {s[2:]}")
            return
        if s.startswith("Connected ["):
            self._server_answered()
            self.view._set_status("running")  # connection is up, scanning/syncing
            # not classify()'s host: unison sorts the two, it may be this one
            self.main.log_event(self.view.display_name(), "info",
                                f"Connected to {self.profile['host']}")
            return
        if s == "Looking for changes" or s.startswith("Sleeping for"):
            if self._round_open:  # the details we were waiting for never came
                self._round_ended()
            if s == "Looking for changes":
                self._server_answered()
                # head of a round: the elapsed time in "Synced … in N s"
                # counts from here, not from the process start
                self._round_open = True
                self._round_start_time = time.monotonic()
                self._scanning("Looking for changes")
            return
        if s == "Waiting for changes from server":
            self._scanning(f"Waiting for {self.profile['host']} to finish looking for changes")
            return
        self._scan_timer.stop()
        if s.startswith(FIRST_SYNC):
            self._note_first_sync()
            return
        if self._stopping and s == "Terminated!":
            return
        if s.startswith("Nothing to do"):
            self._clear_progress()
            if not self._last_watch:  # an idle poll round would repeat this every 30 s
                self._emit(line)
            self._round_open = True
            self._round_ended()
            return
        counts = summary_counts(s)
        if counts:
            self._server_answered()
            self._clear_progress()
            _done, skipped, failed = counts
            self._round_open = True
            self._round_failed = failed > 0
            self._details_left = skipped + failed
            self._summary = line
            if not self._details_left:
                self._round_ended()
            return
        if is_detail(line):
            self._on_detail(line, s)
            return
        if s.startswith("[END] "):
            self._activity_file = s.removeprefix("[END] ")
            self.view._set_activity(self._activity_file)
        self._emit(line)

    def _scanning(self, text: str):
        if self.view.current_state() == "watching":
            return  # routine rounds of a live watch
        self._scan_text = text
        self.view._set_activity(text)
        if self.process:
            self._scan_timer.start()

    def _show_scan_time(self):
        minutes, seconds = divmod(int(time.monotonic() - self._round_start_time), 60)
        self.view._set_activity(f"{self._scan_text} · {minutes}:{seconds:02d}")

    def _note_first_sync(self):
        if self.profile.get("last_sync"):
            self.main.log_event(
                self.view.display_name(), "warn",
                "⚠ Unison has no record of the earlier syncs of this pair (its memory in "
                "~/.unison was removed, or a computer changed name). It compares "
                "everything again: files that differ become conflicts, and files deleted "
                "on one side come back.")
        else:
            self.main.log_event(
                self.view.display_name(), "info",
                "First sync of this pair: every file is compared, which can take a long "
                "time for a big folder. Stopping is safe; the next sync carries on.")

    def _on_detail(self, line: str, s: str):
        """One skipped:/failed: line. Each round of a polling watch lists the
        same items again, so only new ones are logged."""
        self._round_open = True
        held = skipped_deletion_path(s)
        conflict = skipped_conflict_path(s)
        one_way = direction(self.profile) != "both"
        if one_way and held is not None:
            self._extras += 1  # exists only on the target, which is fine
        elif held is not None and held not in self._held_deletions:
            self._held_deletions.append(held)
        elif conflict is not None and conflict not in self._held_conflicts:
            self._held_conflicts.append(conflict)
        self._round_skips.add(s)
        if s not in self._logged_skips and not (one_way and held is not None):
            self._logged_skips.add(s)
            self._new_skips += 1
            if self._new_skips <= _MAX_SKIP_LINES:
                self._emit(line)
        self._details_left -= 1
        if self._details_left == 0:
            self._round_ended()

    def _emit(self, line: str):
        """Classify one raw unison line and hand it to the log.

        Until the server answers, and for lines about a lost connection,
        nothing is logged yet: only the exit tells whether they were a real
        problem or just the other computer being off (see _on_finished). The
        same goes for a watcher that cannot start, since polling replaces it."""
        result = classify(line, elapsed=time.monotonic() - self._round_start_time)
        if result is None:
            return
        if self.process and (not self._connected or offline_reason(line)
                             or "Lost connection with the server" in line
                             or "Filesystem watcher error" in line
                             or "The watcher can be disabled" in line):
            self._held_log.append(result)
            return
        self.main.log_event(self.view.display_name(), *result)

    def _server_answered(self):
        self._connected = True
        self._offline = False
        self._flush_held_log()

    def _flush_held_log(self):
        held, self._held_log = self._held_log, []
        for level, message in held:
            self.main.log_event(self.view.display_name(), level, message)

    # ---------- deletion guard ----------

    def _round_ended(self):
        """Evaluate the round that just finished (watch rounds and manual
        syncs alike): what unison held back, and what is left in conflict.

        A round is a FULL scan (manual sync, the first round of a watch, or
        any round of the polling fallback: -repeat 30 always re-lists
        everything) or a PARTIAL round (fsmonitor watch: an event-triggered
        round only re-lists the paths that changed, so an unrelated event
        must not blank out what a previous round already found). Full rounds
        replace the pending sets; partial rounds only union new entries in,
        and an empty partial round leaves prompted state alone.
        """
        self._round_open = False
        self._details_left = 0
        held, self._held_deletions = self._held_deletions, []
        conflicts, self._held_conflicts = set(self._held_conflicts), []
        self._only_skips = bool(self._round_skips) and not self._round_failed
        self._log_summary()
        changes, self._held_changes = self._held_changes, {}
        this_round = {
            (rel, changes[rel][0] if rel in changes
             else deletion_direction(self.profile["local"], rel)) for rel in held
        }
        replaced = {rel for rel in held if changes.get(rel, ("", "deleted"))[1] != "deleted"}
        self.replaced = replaced | (
            set() if self._full_scan or self._poll_fallback else self.replaced - set(held))
        if self._full_scan or self._poll_fallback:
            self._pending_deletions = this_round
            if not self._pending_deletions:
                self._prompted_deletions.clear()
            self.conflicts = conflicts
            self._logged_skips = set(self._round_skips)
        else:
            self._pending_deletions |= this_round
            self.conflicts |= conflicts
        self._round_skips = set()
        self._full_scan = not self._last_watch
        if self._last_watch and self.process:
            self.view._set_activity("")
            self.view._set_status("watching")
        self.view.on_pending_changed()
        if self._pending_deletions - self._prompted_deletions:
            self._prompted_deletions |= self._pending_deletions
            self.view.request_deletions_prompt()
        if self._round_failed:
            self._round_failed = False
            return
        # displayed timestamp is always fresh; disk write at most once a minute
        # (polling watch ends a round every 30 s), tracked against the last
        # value actually persisted so a steady 30 s cadence still saves hourly
        self.profile["last_sync"] = time.time()
        if self.profile["last_sync"] - self._last_sync_saved >= 60:
            self.main.persist()
            self._last_sync_saved = self.profile["last_sync"]

    def _log_summary(self):
        line, self._summary = self._summary, ""
        new, self._new_skips = self._new_skips, 0
        if new > _MAX_SKIP_LINES:
            self.main.log_event(
                self.view.display_name(), "warn",
                f"⚠ … and {new - _MAX_SKIP_LINES} more like these")
        extras, self._extras = self._extras, 0
        if extras:  # not worth the "partial sync" warning
            line = line.replace(f"{extras} skipped", "0 skipped")
            if self._full_scan and not self._poll_fallback:
                target = ("this computer" if direction(self.profile) == "to_local"
                          else self.profile["host"])
                self.main.log_event(
                    self.view.display_name(), "info",
                    f"Left alone: {extras} item{'s' if extras != 1 else ''} "
                    f"found only on {target}")
        counts = summary_counts(line)
        # a watch round that moved nothing and only met known skips is no news
        if counts and (counts[0] or counts[2] or new or not self._last_watch):
            self._emit(line)

    def forget_pending(self):
        """The pair was edited: decisions still open no longer apply. What is
        still true of them comes back with the next full scan."""
        self._pending_deletions = set()
        self._prompted_deletions = set()
        self.conflicts = set()
        self._poll_fallback = False
        self.view.on_pending_changed()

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
        self._scan_timer.stop()
        self.view._set_activity("")
        self.view.hide_progress()
        self.main.report_progress(self.view, None, "")

    # ---------- process lifecycle ----------

    def stop(self):
        """Ask unison to stop. It exits on its own once it has cleaned up its
        partial copies; see wait_stopped() to block until then."""
        self._stopping = self._asked_to_stop = True
        self._retry_timer.stop()
        if self.process:
            self._clear_progress()
            self.view._set_activity("Stopping…")
            self.process.terminate()
            self._kill_timer.start(STOP_GRACE_MS)
        elif self.view.current_state() in ("retry", "offline", "watching"):
            # cancelled while waiting for the next try or round: nothing left to
            # finish and flip the status back, or the card would show it forever
            self._offline = False
            self.view._set_status("idle")

    def wait_stopped(self, ms: int = STOP_GRACE_MS):
        """Block until a stop()ped process is gone, killing it after ms."""
        proc = self.process
        if proc and not proc.waitForFinished(ms):
            proc.kill()
            proc.waitForFinished(1000)

    def cancel_job(self):
        """Stop all: end a dialog's one-shot run without blocking."""
        if self.job:
            self.job_cancelled = True
            self.job.terminate()

    def shutdown(self):
        """stop(), and never start again."""
        self._closed = True
        self.stop()

    def is_busy(self) -> bool:
        return self.process is not None or self._on_hold

    def is_held(self) -> bool:
        """A dialog is running its own unison on this pair."""
        return self._on_hold

    def hold(self):
        """Keep unison off the replicas while a dialog runs its own unison on
        them: unison itself does not stop two runs from colliding."""
        self._on_hold = True

    def release(self):
        self._on_hold = False
        if (self.view.is_watch_on() and not self.process
                and not self._retry_timer.isActive()):
            self._start_unison(watch=True)

    def _on_error(self, error: QProcess.ProcessError):
        if error == QProcess.ProcessError.FailedToStart:
            self.main.log_event(
                self.view.display_name(), "error",
                f"✕ Could not run {self.program}: {self.process.errorString()}")
            self._cleanup("error")
            self.view.set_watch_on(False)

    def _ended_on_request(self):
        self._held_log = []
        self._cleanup("idle")
        if self._stopping:
            self.view.set_watch_on(False)
        elif self.view.is_watch_on():  # switched on again meanwhile
            self._start_unison(watch=True)

    def _on_finished(self, code: int, _status):
        if self._line_buf:
            self._handle_line(self._line_buf)
            self._line_buf = ""
        tail = self._output_tail
        was_watch = self._last_watch
        # a round still open at the exit is evaluated now, but only if it was
        # completed (0 = clean, 1 = skips): a failed connect, fatal abort
        # (exit 3) or killed process finished no round — evaluating it would
        # blank the pending badge, re-arm the auto-prompt and bump last_sync
        # on a run that synced nothing.
        # (!= CrashExit rather than == NormalExit: tests drive _on_finished
        # with a None status, which must stay on the completed-round path)
        if (code in (0, 1) and _status != QProcess.ExitStatus.CrashExit
                and self._round_open):
            self._round_ended()
        # exit 1 just means "some items skipped": with deletions held back by
        # the guard, or conflicts waiting for a decision, that is expected
        ok = code == 0 or (code == 1 and self._only_skips)
        self._only_skips = False

        if self._asked_to_stop:  # the exit code says nothing then
            self._ended_on_request()
            return
        if ok:
            self._flush_held_log()
            self._cleanup("idle")
            if self.view.is_watch_on():
                if was_watch:
                    self._schedule_retry()
                else:  # switched on while this one-shot sync was running
                    self._start_unison(watch=True)
            return

        if ("Host key verification failed" in tail
                or "IDENTIFICATION HAS CHANGED" in tail
                or ("Host key for" in tail and "has changed" in tail)):
            self._fail(f"unison exited (code {code})")
            self.view.request_hostkey_fix()
            return

        if is_replica_wipe(tail):
            # retrying would abort the same way forever: stop the watch and
            # let the user decide what to do with the emptied replica
            self._fail(f"unison exited (code {code})")
            self.view.request_wipe_recovery(resume_watch=was_watch)
            return

        reason = fatal_reason(tail, self.profile, connected=self._connected)
        if reason:
            self._fail(reason)
            return

        unreachable = None if self._connected else next(
            filter(None, map(offline_reason, tail.splitlines())), None)
        if unreachable:
            self._server_offline(unreachable)
            return

        # e.g. "unable to start inotify: system limit reached": other programs
        # may hold every watcher the system allows
        no_watcher = "Filesystem watcher error" in tail
        if (was_watch and not self._poll_fallback
                and (no_watcher or "No file monitoring helper program found" in tail)):
            self._poll_fallback = True
            self._held_log = []
            where = (self.profile["host"]
                     if re.search(r"Server: (?:No file monitoring|Filesystem watcher)", tail)
                     else "this computer")
            why = (f"The system cannot watch more files on {where} (its inotify limit is "
                   "used up)" if no_watcher else f"'unison-fsmonitor' is missing on {where}")
            self.main.log_event(
                self.view.display_name(), "warn",
                f"⚠ {why} — falling back to polling every {POLL_INTERVAL_SEC} s",
            )
            self._cleanup("idle")
            if self.view.is_watch_on():
                self._start_unison(watch=True)
            return

        if self._connected and "Lost connection with the server" in tail:
            self._held_log = []
            self.main.log_event(
                self.view.display_name(), "warn", "⚠ The connection was lost")
        else:
            self._flush_held_log()
            if code != 2:  # 2 = some items failed, and those are in the log
                self.main.log_event(
                    self.view.display_name(), "error", f"✕ unison exited (code {code})")
        self._cleanup("error")
        if self.view.is_watch_on():
            self._schedule_retry()

    def _fail(self, reason: str):
        """A failure only the user can fix: stop, and say so in red."""
        self._flush_held_log()
        self.main.log_event(self.view.display_name(), "error", f"✕ {reason}")
        self._cleanup("error")
        self._stopping = True
        self._offline = False
        self.view.set_watch_on(False)

    def _server_offline(self, why: str):
        """The other computer is off or out of reach: normal, not an error.
        Said once; a watch then keeps trying until it answers."""
        self._held_log = []
        watching = self.view.is_watch_on()
        if not self._offline:
            self.main.log_event(
                self.view.display_name(), "warn",
                f"{peer(self.profile)} is offline or out of reach ({why}). "
                + ("Trying again quietly until it answers." if watching
                   else "Nothing was synced; try again when it is on."))
        self._offline = watching
        self._retry_secs = 0
        self._cleanup("offline")
        if watching:
            self._schedule_retry("offline")

    def _schedule_retry(self, state: str = "retry"):
        """Daemon mode: the watch must stay alive while the button is on."""
        healthy = state == "retry" and time.monotonic() - self._start_time > 120
        delay = 5 if healthy else self._restart_delay
        self._restart_delay = 5 if healthy else min(self._restart_delay * 2, 60)
        if state == "retry":
            self.main.log_event(
                self.view.display_name(), "warn",
                f"↻ Watch interrupted, retrying in {delay} s")
        self._retry_secs = delay
        self.view._set_status(state)
        self._retry_timer.start(delay * 1000)

    def _restart_watch(self):
        if self._stopping or not self.view.is_watch_on():
            self.view._set_status("idle")
            return
        if self.process or self._on_hold:  # wait for the other run to finish
            self._retry_timer.start(10_000)
            return
        self._start_unison(watch=True)

    def _cleanup(self, state: str):
        """Forget the finished process and show state on the card."""
        self._kill_timer.stop()
        cleanup_wrapper(self._askpass_file)
        self._askpass_file = None
        self._clear_progress()
        if self.process:
            self.process.deleteLater()
            self.process = None
        self.view.set_sync_enabled(True)
        self.view._set_status(state)
        # flush a last_sync recorded since the last throttled persist, so the
        # final round of a sync/watch session is never lost
        if self.profile.get("last_sync", 0) > self._last_sync_saved:
            self.main.persist()
            self._last_sync_saved = self.profile["last_sync"]
