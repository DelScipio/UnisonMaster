"""Sync engine of a cloud pair: SyncEngine's supervision (retries, holds,
stopping, card states) around a short sequence of rclone runs.

Each run is one step of rclone_cmd.prepare(). A two-way sync is check → sync,
or mkdir → resync when there is no record of an earlier one. Once the user has
agreed to the deletions it is check → apply, and to undo them, back → check →
sync. rclone cannot wait for changes, so a watch repeats that every poll_secs.
"""

import time

from PySide6.QtCore import QProcess, QTimer

from . import rclone_cmd as rc
from .config import load_settings
from .log_model import DIRECTION_ARROWS, short_path
from .sync_engine import SyncEngine
from .unison_cmd import direction

CLOUD_POLL_SEC = 300

# failed items logged per run; the rest are usually the same problem
_MAX_ERRORS = 20


class CloudEngine(SyncEngine):
    def __init__(self, view, main, profile: dict):
        super().__init__(view, main, profile)
        self.poll_secs = CLOUD_POLL_SEC
        self._step = ""          # step running now, or to start with next time
        self._approved: set[tuple[str, str]] = set()  # deletions the user agreed to
        self._back: dict[str, list[str]] = {}  # side that lost them -> files to bring back
        self._settled = False    # that step is the user's answer, not a routine sync
        self._announced = False  # this sync has its line in the log
        self._live = False       # the watch has completed a round
        self._sync_start = 0.0
        self._reset_step()

    def _reset_step(self):
        self._errors: list[str] = []
        self._deleted: dict[str, set[str]] = {"local": set(), "remote": set()}
        self._queued: list[tuple[str, str]] = []
        self._unchanged = False
        self._items = 0

    def settle(self, step: str):
        """The user's answer, for the next run: "apply" the deletions held back,
        bring them "back", or "resync" after a side was emptied."""
        if step == "apply":
            # not at once: more may have been deleted since they were shown
            self._approved = set(self._pending_deletions)
            step = ""
        elif step == "back":
            for rel, side in sorted(self._pending_deletions):
                self._back.setdefault(side, []).append(rel)
            step = "back" if self._back else ""
        self._step = step
        self._settled = True

    # ---------- starting ----------

    def _first_step(self) -> str:
        if direction(self.profile) != "both":
            return "copy"
        if rc.needs_resync(self.profile):
            return "mkdir"
        if self._approved:
            return "check"
        # shortcut: a file deleted between the check and the sync right after it
        # goes through unasked (it is in the backups); a planner of our own
        # would be needed to close that gap
        return "check" if load_settings()["deletion_guard"] else "sync"

    def _prepare(self, watch: bool):
        problem = rc.preflight(self.profile)
        if problem:
            return problem, None, []
        self._step = self._step or self._first_step()
        self._sync_start = self._sync_start or time.monotonic()
        if self._step == "back":
            args = rc.prepare(self.profile, "back", *self._back.popitem())
        else:
            args = rc.prepare(self.profile, self._step)
        self.program = rc.find_rclone()
        self._reset_step()
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.setStandardInputFile(QProcess.nullDevice())
        return None, proc, args

    def _announce(self, watch: bool):
        # routine rounds of a watch, and retries without a connection, are silent
        if self._announced or self._offline or (self._live and watch and not self._settled):
            return
        self._announced = True
        self._live = False
        way = direction(self.profile)
        self._say("info", f"$ rclone {short_path(self.profile['local'])} "
                          f"{DIRECTION_ARROWS[way]} {self.profile['cloud']}: "
                          f"{self.profile['remote']}" + (" · watch" if watch else "")
                  + (" · one-way, deletes nothing" if way != "both" else ""))
        if self._step == "mkdir":
            self._say("info", "Comparing every file on both sides, which can take a long time "
                              "for a big folder. Of two different versions the newer wins, and "
                              "the older goes to the backups.")
        self.view._set_status("running")
        self.view._set_activity("Comparing both sides")

    def _say(self, level: str, message: str):
        self.main.log_event(self.view.display_name(), level, message)

    # ---------- output ----------

    def _handle_line(self, line: str):
        event = rc.read_line(line)
        if event is None:
            return
        kind, first, second = event
        if kind == "error":
            self._errors.append(second)
        elif kind == "deleted":
            self._deleted[first].add(second)
        elif kind == "queued":
            self._queued.append((first, second))
        elif kind == "unchanged":
            self._unchanged = True
        elif self._step == "check":
            return  # only a rehearsal: the rest did not happen
        elif kind == "stats":
            self._items = first
            if second:
                self._report_progress(*second)
        elif kind == "conflict":
            self.conflicts.add(second)
            self._say("warn", f"⚠ Conflict: {second} changed on both sides. Both versions are "
                              "kept, with “conflict” in their names.")
        else:
            if first == "ok":
                self._activity_file = second.removeprefix("Copied ")
                self.view._set_activity(self._activity_file)
            self._say(first, second)

    def _held_deletions_found(self) -> set[tuple[str, str]]:
        """What the check would delete. The queue has full paths in a form that
        depends on the account; the other list has the relative ones."""
        held = set()
        for side, full in self._queued:
            parts = full.split("/")
            held.add((next((rel for i in range(len(parts))
                            if (rel := "/".join(parts[i:])) in self._deleted[side]), full), side))
        return held

    # ---------- finishing ----------

    def _on_finished(self, code: int, status):
        if self._line_buf:
            self._handle_line(self._line_buf)
            self._line_buf = ""
        if self._asked_to_stop:
            self._ended_on_request()
            return
        if code != 0 or status == QProcess.ExitStatus.CrashExit:
            self._run_failed(code)
        elif self._step == "mkdir":
            self._go_on("resync")
        elif self._step == "back":
            self._go_on("back" if self._back else "")  # "" = a sync from the start
        elif self._step == "check" and not self._unchanged:
            held = self._held_deletions_found()
            if held and held <= self._approved:
                self._go_on("apply")
            elif held:
                self._hold_deletions(held)
            else:
                self._go_on("sync")
        else:
            self._synced()

    def _go_on(self, step: str):
        self.process.deleteLater()
        self.process = None
        self._step = step
        self._start_unison(self._last_watch)

    def _hold_deletions(self, held: set[tuple[str, str]]):
        new = held - self._prompted_deletions
        self._pending_deletions = held
        self._prompted_deletions |= held
        if new:
            count = len(held)
            self._say("warn", f"⚠ Held back {count} deletion{'s' if count != 1 else ''}. "
                              "Nothing in this pair syncs until you decide about "
                              f"{'them' if count != 1 else 'it'}.")
        self._round_over()
        self.view.on_pending_changed()
        if new:
            self.view.request_deletions_prompt()

    def _synced(self):
        if self._items:
            self._say("ok", f"✓ Synced — {self._items} item{'s' if self._items != 1 else ''}"
                            f" in {time.monotonic() - self._sync_start:.1f} s")
        elif self._announced:
            self._say("ok", "✓ Already up to date")
        self._pending_deletions = set()
        self._prompted_deletions = set()
        self.profile["last_sync"] = time.time()
        self._round_over()
        self.view.on_pending_changed()

    def _round_over(self):
        """Back to idle, or to waiting for the next round of the watch."""
        self._offline = False
        self._restart_delay = 5
        was_watch = self._last_watch
        if not self.view.is_watch_on():
            self._cleanup("idle")
        elif was_watch:
            self._cleanup("watching")
            self._live = True
            self._retry_timer.start(self.poll_secs * 1000)
        else:  # switched on while a one-shot sync was running
            self._cleanup("idle")
            # not from here: the caller still has things to show
            QTimer.singleShot(0, self, self._restart_watch)

    def _run_failed(self, code: int):
        kind, why = rc.failure("\n".join(self._errors), self.profile)
        if kind == "offline":
            self._server_offline(why)
        elif kind:
            self._fail(why)
            if kind == "empty":
                self.view.request_wipe_recovery(resume_watch=self._last_watch)
        else:
            for error in list(dict.fromkeys(self._errors))[:_MAX_ERRORS]:
                self._say("error", f"✕ {error}")
            watching = self.view.is_watch_on()
            self._say("error", f"✕ rclone exited (code {code})" + (
                f"; trying again in {self.poll_secs // 60} min" if watching else ""))
            self._cleanup("error")
            if watching:
                # not sooner: a file that always fails would list the whole
                # account again and again
                self._retry_timer.start(self.poll_secs * 1000)

    def _cleanup(self, state: str):
        super()._cleanup(state)
        self._step = ""
        self._approved = set()
        self._back = {}
        self._sync_start = 0.0
        self._settled = self._announced = self._live = False
