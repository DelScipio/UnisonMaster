"""Watch supervisor: retry scheduling, cancellation, and status feedback."""

import re
import shlex
import time

import pytest
from PySide6.QtCore import QProcess

import unisonmaster.sync_engine as se
from unisonmaster.profile_row import ProfileRow
from unisonmaster.unison_cmd import build_argv


class StubMain:
    def __init__(self):
        self.lines: list[str] = []
        self.events: list[tuple[str, str, str]] = []
        self.profiles: list[dict] = []

    def log(self, text, raw=False, level="info"):
        self.lines.append(text)

    def log_event(self, pair, level, message):
        self.events.append((pair, level, message))
        self.lines.append(message)

    def report_progress(self, row, pct, detail):
        pass

    def persist(self):
        pass

    def _refresh_pairs(self):
        pass


PROFILE = {
    "name": "Test",
    "local": "/tmp/does-not-matter",
    "user": "dev",
    "host": "example",
    "port": 22,
    "remote": "/ws/Test",
    "ignores": [],
}


@pytest.fixture
def row(qapp, monkeypatch):
    # PROFILE's folder does not exist; these tests never really start unison
    monkeypatch.setattr(se, "preflight", lambda _profile: None)
    main = StubMain()
    r = ProfileRow(main, dict(PROFILE))
    yield r
    r.engine._retry_timer.stop()
    r.deleteLater()


def _fail_watch_process(row):
    """Simulate a watch-mode unison process dying with a nonzero exit."""
    row.watch_btn.setChecked(True)
    row.engine._last_watch = True
    row.engine._stopping = False
    row.engine._start_time = time.monotonic()
    row.engine.process = QProcess(row)
    row.engine._on_finished(1, None)


def test_watch_failure_schedules_single_retry_timer(row):
    _fail_watch_process(row)
    assert row.engine._retry_timer.isActive()
    assert row.engine._retry_timer.isSingleShot()


def test_no_duplicate_retry_chains(row, qapp):
    """The historical bug: a deferred _restart_watch plus a process death
    left two independent restart loops alive. Rescheduling must replace
    the pending retry, so exactly one restart happens."""
    _fail_watch_process(row)

    # retry fires while a manual process is running -> deferred
    row.engine.process = QProcess(row)
    row.engine._restart_watch()
    assert row.engine._retry_timer.isActive()

    # that process dies too -> reschedules; must still be the one timer
    row.engine._on_finished(1, None)
    assert row.engine._retry_timer.isActive()

    starts = []
    row.engine._start_unison = lambda watch: starts.append(watch)
    row.engine._retry_timer.stop()
    row.engine._retry_timer.start(0)  # fire the pending retry now
    for _ in range(10):
        qapp.processEvents()
    assert starts == [True]


def test_stop_watch_cancels_pending_retry(row):
    _fail_watch_process(row)
    assert row.engine._retry_timer.isActive()
    row.stop_watch()
    assert not row.engine._retry_timer.isActive()


def test_retry_state_is_visible_not_green(row):
    _fail_watch_process(row)
    assert "retry" in row.status.toolTip().lower()


def test_connected_line_is_logged(row):
    row.engine._handle_line("Connected [//abc//ws/Test -> //fedora//home/x/Test]")
    # unison lists the two machines alphabetically, so abc may be this one
    assert "Connected to example" in row.main.lines


def test_steady_watch_sets_watching_status(row):
    row.engine._last_watch = True
    row.engine.process = QProcess(row)
    row._set_status("running")
    # printed while the server is still scanning: a first scan of a big tree
    # must not already look like a live watch
    row.engine._handle_line("Looking for changes")
    row.engine._handle_line("  Waiting for changes from server")
    assert row.status.toolTip() == "Syncing…"
    assert "last_sync" not in row.profile
    row.engine._handle_line("Nothing to do: replicas have not changed since last sync.")
    assert row.status.toolTip() == "Watching for changes"
    row.engine.process = None


def test_poll_round_complete_sets_watching_status(row):
    row.engine._last_watch = True
    row.engine.process = QProcess(row)
    row._set_status("running")
    row.engine._handle_line("Synchronization complete at 01:18:06  (1 item transferred)")
    assert row.status.toolTip() == "Watching for changes"
    row.engine.process = None


def test_start_watch_when_already_watching_logs_a_hint(row):
    row.watch_btn.setChecked(True)
    row.start_watch()
    assert any("already watching" in line for line in row.main.lines)


def test_scan_spinner_lines_are_not_logged(row):
    for ch in "\\|/-":
        row.engine._handle_line(f"{ch} GammaSegmenter/RawSets/_consumed/bs80k/638.jpg")
    assert row.main.lines == []


def test_poll_sleep_chatter_is_not_logged(row):
    row.engine._handle_line("Sleeping for 30 seconds...")
    assert row.main.lines == []


def test_nothing_to_do_is_quiet_in_watch_mode_but_sets_watching(row):
    row.engine._last_watch = True
    row.engine.process = QProcess(row)
    row._set_status("running")
    row.engine._handle_line("Nothing to do: replicas have not changed since last sync.")
    assert row.status.toolTip() == "Watching for changes"
    assert row.main.lines == []
    row.engine.process = None


def test_nothing_to_do_is_logged_for_manual_sync(row):
    row.engine._last_watch = False
    row.engine._handle_line("Nothing to do: replicas have not changed since last sync.")
    assert any("Already up to date" in line for line in row.main.lines)


# ---------- backoff & fsmonitor fallback ----------


def test_backoff_doubles_and_caps_at_60(row):
    delays = []
    for _ in range(6):
        _fail_watch_process(row)          # fast failure (ran < 120 s)
        delays.append(row.engine._retry_timer.interval() // 1000)
        row.engine._retry_timer.stop()
    assert delays == [5, 10, 20, 40, 60, 60]


def test_backoff_resets_after_healthy_run(row):
    for _ in range(3):
        _fail_watch_process(row)          # escalate the backoff to 40 s
        row.engine._retry_timer.stop()
    row.watch_btn.setChecked(True)
    row.engine._last_watch = True
    row.engine._stopping = False
    row.engine._start_time = time.monotonic() - 300   # ran > 120 s: healthy run
    row.engine.process = QProcess(row)
    row.engine._on_finished(1, None)
    assert row.engine._retry_timer.interval() == 5000  # back to the 5 s floor
    assert row.engine._restart_delay == 5
    row.engine._retry_timer.stop()


def test_fsmonitor_fallback_restarts_immediately_in_poll_mode(row):
    starts = []
    row.engine._start_unison = lambda watch: starts.append(watch)
    row.watch_btn.setChecked(True)
    row.engine._last_watch = True
    row.engine._stopping = False
    row.engine._start_time = time.monotonic()
    row.engine._output_tail = "Fatal error: No file monitoring helper program found"
    row.engine.process = QProcess(row)
    row.engine._on_finished(3, None)
    assert row.engine._poll_fallback is True
    assert starts == [True]               # instant restart, no backoff wait
    assert not row.engine._retry_timer.isActive()


@pytest.mark.parametrize("prefix, where", [
    ("Error: ", "this computer"), ("Error: Server: ", "example")])
def test_watch_polls_when_the_system_cannot_watch_more_files(row, prefix, where):
    starts = []
    row.engine._start_unison = lambda watch: starts.append(watch)
    row.watch_btn.setChecked(True)
    row.engine._last_watch = True
    row.engine._output_tail = (
        prefix + "Filesystem watcher error: unable to start inotify: system limit reached "
        '(you can do a web search for "inotify max_user_instances" to understand)')
    row.engine.process = QProcess(row)
    row.engine._on_finished(3, None)
    assert row.engine._poll_fallback is True and starts == [True]
    events = [(level, m) for _p, level, m in row.main.events]
    assert [level for level, _m in events] == ["warn"]
    assert where in events[0][1] and "inotify" in events[0][1]


def test_a_missing_watcher_leaves_no_red_line(row):
    row.engine.process = QProcess(row)
    row.engine._connected = True
    row.engine._handle_line("Error: Filesystem watcher error: unable to start inotify: x")
    row.engine._handle_line("The watcher can be disabled by setting preference 'watch' to false")
    assert row.main.events == [] and len(row.engine._held_log) == 2


def test_fsmonitor_fallback_triggers_only_once(row):
    starts = []
    row.engine._start_unison = lambda watch: starts.append(watch)
    row.engine._poll_fallback = True             # fallback already engaged
    row.watch_btn.setChecked(True)
    row.engine._last_watch = True
    row.engine._stopping = False
    row.engine._start_time = time.monotonic()
    row.engine._output_tail = "Fatal error: No file monitoring helper program found"
    row.engine.process = QProcess(row)
    row.engine._on_finished(3, None)
    assert starts == []                   # second time: normal retry path
    assert row.engine._retry_timer.isActive()
    row.engine._retry_timer.stop()


def test_poll_fallback_switches_repeat_flag(row, monkeypatch, tmp_path):
    import unisonmaster.unison_cmd as uc
    from unisonmaster.config import DEFAULT_SETTINGS

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(uc, "load_settings", lambda: dict(DEFAULT_SETTINGS))
    assert build_argv(row.profile, watch=True)[-2:] == ["-repeat", "watch"]
    assert build_argv(row.profile, watch=True, poll_fallback=True)[-2:] == ["-repeat", "30"]
    assert "-repeat" not in build_argv(row.profile, watch=False)


def test_start_unison_forwards_engine_poll_fallback_to_build_argv(row, monkeypatch, tmp_path):
    """_start_unison must pass its own live self._poll_fallback through to
    build_argv - not a hardcoded literal - so a host without a remote
    fsmonitor actually gets the polling -repeat interval once the engine
    flips into fallback. A typo on that pass-through (wrong attribute, or
    dropping the kwarg) would otherwise ship with nothing catching it."""
    import unisonmaster.sync_engine as se
    import unisonmaster.unison_cmd as uc
    from unisonmaster.config import DEFAULT_SETTINGS

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(uc, "load_settings", lambda: dict(DEFAULT_SETTINGS))
    # never actually spawn a process
    monkeypatch.setattr(QProcess, "start", lambda self, *a, **k: None)

    real_build_argv = se.build_argv
    calls = []  # (poll_fallback kwarg seen, argv build_argv returned)

    def spy(profile, *, watch=False, poll_fallback=False):
        result = real_build_argv(profile, watch=watch, poll_fallback=poll_fallback)
        calls.append((poll_fallback, result))
        return result

    monkeypatch.setattr(se, "build_argv", spy)

    row.engine._poll_fallback = False
    row.engine._start_unison(watch=True)
    uc.cleanup_wrapper(row.engine._askpass_file)
    row.engine.process = None  # let a second start through

    row.engine._poll_fallback = True
    row.engine._start_unison(watch=True)
    uc.cleanup_wrapper(row.engine._askpass_file)
    row.engine.process = None

    assert [pf for pf, _ in calls] == [False, True]
    assert calls[0][1][-2:] == ["-repeat", "watch"]
    assert calls[1][1][-2:] == ["-repeat", "30"]


# ---------- deletion guard ----------

SKIPPED = "  skipped: {} (would delete a file with nodeletion or nodeletionpartial set)"
ROUND_END = "Synchronization complete at 01:18:06  (0 items transferred, {} skipped, 0 failed)"
SLEEPING = "Sleeping for 30 seconds..."
NEXT_ROUND = "Looking for changes"


def _guard_settings(monkeypatch, tmp_path, on=True):
    import unisonmaster.unison_cmd as uc
    from unisonmaster.config import DEFAULT_SETTINGS
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    current = {**DEFAULT_SETTINGS, "deletion_guard": on}
    monkeypatch.setattr(uc, "load_settings", lambda: current)
    return current


def test_unison_args_include_nodeletion_on_both_roots(row, monkeypatch, tmp_path):
    _guard_settings(monkeypatch, tmp_path)
    args = build_argv(row.profile, watch=False)
    idx = [i for i, a in enumerate(args) if a == "-nodeletion"]
    assert [args[i + 1] for i in idx] == [
        "/tmp/does-not-matter", "ssh://dev@example:22//ws/Test"]


def test_unison_args_without_guard_when_disabled(row, monkeypatch, tmp_path):
    _guard_settings(monkeypatch, tmp_path, on=False)
    assert "-nodeletion" not in build_argv(row.profile, watch=False)


def _feed_round(row, rels):
    """Real unison transcript order: the summary line comes first, the
    'skipped:' lines are printed AFTER it, and the round is evaluated once
    as many of them arrived as the summary announced."""
    row.engine._handle_line(ROUND_END.format(len(rels)))
    for rel in rels:
        row.engine._handle_line(SKIPPED.format(rel))
    row.engine.process = QProcess(row)
    row.engine._on_finished(1 if rels else 0, None)


def test_held_deletions_show_badge_and_prompt_once(row, monkeypatch):
    prompts = []
    monkeypatch.setattr(row, "_open_deletions_dialog", lambda: prompts.append(1))
    _feed_round(row, ["a.txt", "b/dir"])
    assert row.pending_btn.isVisible() is False  # row itself is not shown…
    assert "2 deletions pending" in row.pending_btn.text()
    assert prompts == [1]
    # identical next round: badge stays, no second prompt
    _feed_round(row, ["a.txt", "b/dir"])
    assert prompts == [1]
    # a NEW held deletion appears: prompt again
    _feed_round(row, ["a.txt", "b/dir", "c.txt"])
    assert prompts == [1, 1]
    assert "3 deletions pending" in row.pending_btn.text()


def test_clean_round_clears_pending_state(row, monkeypatch):
    monkeypatch.setattr(row, "_open_deletions_dialog", lambda: None)
    _feed_round(row, ["a.txt"])
    assert row.engine._pending_deletions
    # a later FULL round (manual sync) with nothing held clears pending state
    _feed_round(row, [])
    assert not row.engine._pending_deletions
    assert not row.engine._prompted_deletions
    assert row.pending_btn.isHidden()


def test_direction_uses_local_existence(qapp, monkeypatch, tmp_path):
    main = StubMain()
    r = ProfileRow(main, {**PROFILE, "local": str(tmp_path)})
    monkeypatch.setattr(r, "_open_deletions_dialog", lambda: None)
    (tmp_path / "kept.txt").write_text("x")
    _feed_round(r, ["kept.txt", "gone.txt"])
    assert r.engine._pending_deletions == {("kept.txt", "remote"), ("gone.txt", "local")}
    r.engine._retry_timer.stop()
    r.deleteLater()


def test_exit_1_with_held_deletions_is_not_a_failure(row, monkeypatch):
    monkeypatch.setattr(row, "_open_deletions_dialog", lambda: None)
    row.engine._last_watch = False
    _feed_round(row, ["a.txt"])
    assert row.status.toolTip() != "Last attempt failed"


def test_exit_1_without_held_deletions_still_fails(row):
    row.engine._last_watch = False
    row.engine.process = QProcess(row)
    row.engine._on_finished(1, None)
    assert row.status.toolTip() == "Last attempt failed"


def test_failed_exit_does_not_reset_pending_state(row, monkeypatch):
    """A failed connect / fatal abort (exit 3) completes no round: it must
    not blank the badge, re-arm the auto-prompt, or bump last_sync."""
    prompts = []
    monkeypatch.setattr(row, "_open_deletions_dialog", lambda: prompts.append(1))
    _feed_round(row, ["a.txt"])           # one held deletion, badge on
    assert prompts == [1]
    before_sync = row.profile.get("last_sync")

    row.engine._last_watch = False
    row.engine.process = QProcess(row)
    row.engine._on_finished(3, None)             # e.g. ssh down: no round completed
    assert row.engine._pending_deletions == {("a.txt", "local")}
    assert row.engine._prompted_deletions == {("a.txt", "local")}
    assert "1 deletion pending" in row.pending_btn.text()
    assert row.profile.get("last_sync") == before_sync
    assert prompts == [1]                 # no re-prompt on reconnect churn


def test_deletions_handled_prunes_pending(row, monkeypatch):
    monkeypatch.setattr(row, "_open_deletions_dialog", lambda: None)
    _feed_round(row, ["a.txt", "b.txt"])
    row.deletions_handled(["a.txt"])
    assert row.engine._pending_deletions == {("b.txt", "local")}
    assert "1 deletion pending" in row.pending_btn.text()
    row.deletions_handled(["b.txt"])
    assert not row.engine._pending_deletions
    assert row.pending_btn.isHidden()


def _feed_watch_round(row, rels, boundary):
    """Real transcript order for a watch round: summary, then the skipped
    lines, then (at once when polling, at the next change with fsmonitor)
    the first line of what follows."""
    row.engine._last_watch = True
    row.engine.process = QProcess(row)
    row.engine._handle_line(ROUND_END.format(len(rels)))
    for rel in rels:
        row.engine._handle_line(SKIPPED.format(rel))
    row.engine._handle_line(boundary)


def test_polling_watch_round_evaluates_on_sleeping_for_line(row, monkeypatch):
    prompts = []
    monkeypatch.setattr(row, "_open_deletions_dialog", lambda: prompts.append(1))
    row.engine._poll_fallback = True
    _feed_watch_round(row, ["a.txt"], SLEEPING)
    assert row.engine._pending_deletions == {("a.txt", "local")}
    assert prompts == [1]
    row.engine.process = None


def test_polling_watch_clean_round_clears_pending_state(row, monkeypatch):
    """Polling rounds are full scans (unlike fsmonitor's partial rounds):
    a clean round after one with held deletions replaces the pending set."""
    monkeypatch.setattr(row, "_open_deletions_dialog", lambda: None)
    row.engine._poll_fallback = True
    _feed_watch_round(row, ["a.txt"], SLEEPING)
    assert row.engine._pending_deletions
    _feed_watch_round(row, [], SLEEPING)
    assert not row.engine._pending_deletions
    assert not row.engine._prompted_deletions
    row.engine.process = None


def test_fsmonitor_watch_round_evaluates_without_waiting_for_the_next_change(row, monkeypatch):
    prompts = []
    monkeypatch.setattr(row, "_open_deletions_dialog", lambda: prompts.append(1))
    row.engine._poll_fallback = False
    _feed_watch_round(row, ["a.txt"], "")  # idle: unison prints nothing more
    assert row.engine._pending_deletions == {("a.txt", "local")}
    assert prompts == [1]
    row.engine.process = None


def test_fsmonitor_partial_round_unions_instead_of_replacing(row, monkeypatch):
    """I1: an event-triggered fsmonitor round for an unrelated file does not
    re-list previously held deletions. A spurious/unrelated round must UNION
    into the pending set (and keep the badge/prompted state), not replace it
    with an empty result."""
    monkeypatch.setattr(row, "_open_deletions_dialog", lambda: None)
    row.engine._poll_fallback = False
    _feed_watch_round(row, ["a.txt"], NEXT_ROUND)
    assert row.engine._pending_deletions == {("a.txt", "local")}
    assert row.engine._prompted_deletions == {("a.txt", "local")}

    # spurious round: unrelated file event, unison re-lists nothing held
    _feed_watch_round(row, [], NEXT_ROUND)
    assert row.engine._pending_deletions == {("a.txt", "local")}   # not cleared
    assert row.engine._prompted_deletions == {("a.txt", "local")}  # not cleared
    assert not row.pending_btn.isHidden()

    # a second, different held deletion shows up in a later partial round
    _feed_watch_round(row, ["b.txt"], NEXT_ROUND)
    assert row.engine._pending_deletions == {("a.txt", "local"), ("b.txt", "local")}
    row.engine.process = None


def test_fsmonitor_partial_round_pruned_only_via_deletions_handled(row, monkeypatch):
    monkeypatch.setattr(row, "_open_deletions_dialog", lambda: None)
    row.engine._poll_fallback = False
    _feed_watch_round(row, ["a.txt", "b.txt"], NEXT_ROUND)
    row.deletions_handled(["a.txt"])
    assert row.engine._pending_deletions == {("b.txt", "local")}
    # an empty partial round afterwards must not wipe the remaining item
    _feed_watch_round(row, [], NEXT_ROUND)
    assert row.engine._pending_deletions == {("b.txt", "local")}
    row.engine.process = None


def test_wipe_abort_stops_watch_and_offers_recovery(row, monkeypatch):
    import unisonmaster.profile_row as pr
    offers = []
    monkeypatch.setattr(pr, "offer_wipe_recovery", lambda r, _resume: offers.append(r))
    row.watch_btn.setChecked(True)
    row.engine._last_watch = True
    row.engine._stopping = False
    row.engine._start_time = time.monotonic()
    row.engine._output_tail = (
        "The root of one of the replicas has been completely emptied.\nAborting...")
    row.engine.process = QProcess(row)
    row.engine._on_finished(3, None)
    assert offers == [row]
    assert not row.watch_btn.isChecked()      # watch stopped, no retry loop
    assert not row.engine._retry_timer.isActive()


def test_wipe_abort_on_manual_sync_offers_recovery_without_watch_changes(row, monkeypatch):
    import unisonmaster.profile_row as pr
    offers = []
    monkeypatch.setattr(pr, "offer_wipe_recovery", lambda r, _resume: offers.append(r))
    row.engine._last_watch = False
    row.engine._output_tail = "has been completely emptied"
    row.engine.process = QProcess(row)
    row.engine._on_finished(3, None)
    assert offers == [row]
    assert not row.engine._retry_timer.isActive()


def test_state_label_idle_by_default(row):
    assert row.state_label.full_text() == "Idle"


def test_state_label_shows_retry_delay(row):
    _fail_watch_process(row)
    assert row.state_label.full_text().startswith("Reconnecting in ")
    assert row.state_label.full_text().endswith(" s")


def test_state_label_watching_reflects_poll_fallback(row):
    row._set_status("watching")
    assert row.state_label.full_text() == "Watching (instant)"
    row.engine._poll_fallback = True
    row._set_status("watching")
    assert row.state_label.full_text() == "Watching (polling every 30 s)"


def test_state_label_running_percent_updates(row):
    row._set_status("connect")
    row.engine._report_progress(45, "0/1 (1 MiB of 2 MiB) 2.4 MiB/s 00:13:30 ETA")
    assert row.state_label.full_text() == "Syncing 45%"


def test_round_ended_records_last_sync(row):
    assert "last_sync" not in row.profile
    row.engine._round_ended()
    assert row.profile["last_sync"] > 0
    row._set_status("idle")
    assert row.state_label.full_text().startswith("Idle · synced ")


def test_activity_hidden_by_default(row):
    assert row.activity_label.isHidden()


def test_spinner_line_shows_checking_activity(row):
    row.engine._handle_line("\\ GammaSegmenter/RawSets/1909.jpg")
    assert not row.activity_label.isHidden()
    assert row.activity_label.full_text() == "Checking GammaSegmenter/RawSets/1909.jpg"


def test_end_line_and_progress_combine_into_activity(row):
    row.engine._handle_line("[END] Copying img_1909.jpg")
    row.engine._handle_line("  45% 0/1 (1 MiB of 2 MiB) 2.4 MiB/s 00:13:30 ETA")
    assert (row.activity_label.full_text()
            == "Copying img_1909.jpg · 2.4 MiB/s · ETA 00:13:30")


def test_clear_progress_hides_activity(row):
    row.engine._handle_line("[END] Copying img_1909.jpg")
    row.engine._clear_progress()
    assert row.activity_label.isHidden()


# ---------- last_sync persist throttle ----------


class CountingStubMain(StubMain):
    def __init__(self):
        super().__init__()
        self.persist_count = 0

    def persist(self):
        self.persist_count += 1


@pytest.fixture
def counting_row(qapp):
    main = CountingStubMain()
    r = ProfileRow(main, dict(PROFILE))
    yield r
    r.engine._retry_timer.stop()
    r.deleteLater()


def test_round_ended_persists_first_round_then_throttles(counting_row, monkeypatch):
    t = [1_000.0]
    monkeypatch.setattr(time, "time", lambda: t[0])

    counting_row.engine._round_ended()
    assert counting_row.main.persist_count == 1
    assert counting_row.engine._last_sync_saved == 1_000.0

    # 30 s later (typical polling-watch round): still within the 60 s window
    t[0] = 1_030.0
    counting_row.engine._round_ended()
    assert counting_row.main.persist_count == 1
    assert counting_row.profile["last_sync"] == 1_030.0  # displayed value still fresh

    # another 30 s later: now 60 s past the last *persisted* value
    t[0] = 1_060.0
    counting_row.engine._round_ended()
    assert counting_row.main.persist_count == 2
    assert counting_row.engine._last_sync_saved == 1_060.0


def test_cleanup_flushes_unpersisted_last_sync(counting_row):
    counting_row.profile["last_sync"] = time.time()
    counting_row.engine._last_sync_saved = 0.0
    counting_row.engine._cleanup("idle")
    assert counting_row.main.persist_count == 1
    assert counting_row.engine._last_sync_saved == counting_row.profile["last_sync"]


def test_cleanup_does_not_persist_when_already_flushed(counting_row):
    now = time.time()
    counting_row.profile["last_sync"] = now
    counting_row.engine._last_sync_saved = now
    counting_row.engine._cleanup("idle")
    assert counting_row.main.persist_count == 0


# ---------- edit_profile carry-over ----------


def test_edit_profile_carries_over_last_sync_and_refreshes_label(row):
    row.profile["last_sync"] = 12345.0

    class StubDialog:
        def exec(self):
            return True

        def profile(self):
            return {
                "name": "Renamed", "local": "/tmp/does-not-matter", "host": "example",
                "port": 22, "user": "dev", "password": "", "remote": "/ws/Test",
                "servercmd": "", "ignores": [],
            }

    import unisonmaster.profile_row as pr
    monkeypatch_dialog = StubDialog()
    orig_profile_dialog = pr.ProfileDialog
    pr.ProfileDialog = lambda parent, profile: monkeypatch_dialog
    try:
        row.edit_profile()
    finally:
        pr.ProfileDialog = orig_profile_dialog

    assert row.profile["last_sync"] == 12345.0
    assert row.profile["name"] == "Renamed"
    assert row.state_label.full_text().startswith("Idle · synced ")


def test_edit_profile_without_prior_last_sync_stays_absent(row):
    assert "last_sync" not in row.profile

    class StubDialog:
        def exec(self):
            return True

        def profile(self):
            return {
                "name": "Renamed", "local": "/tmp/does-not-matter", "host": "example",
                "port": 22, "user": "dev", "password": "", "remote": "/ws/Test",
                "servercmd": "", "ignores": [],
            }

    import unisonmaster.profile_row as pr
    orig_profile_dialog = pr.ProfileDialog
    pr.ProfileDialog = lambda parent, profile: StubDialog()
    try:
        row.edit_profile()
    finally:
        pr.ProfileDialog = orig_profile_dialog

    assert "last_sync" not in row.profile
    assert row.state_label.full_text() == "Idle"


# ---------- stale retry status after cancel ----------


def test_stop_watch_during_retry_resets_status_to_idle(row):
    _fail_watch_process(row)
    assert row.engine._retry_timer.isActive()
    row.stop_watch()
    assert not row.engine._retry_timer.isActive()
    assert row.state_label.full_text().startswith("Idle")
    assert row.status.toolTip() == "Idle"


# ---------- classified log events ----------


def test_file_action_is_translated_into_an_event(row):
    row.engine._handle_line("[END] copying photos/a.jpg")
    assert row.main.events[-1] == ("Test", "ok", "↑ Copied photos/a.jpg")


def test_held_deletion_is_logged_as_a_warning(row):
    row.engine._handle_line(
        "skipped: oldset/x.txt (would delete a file with nodeletion set)")
    assert row.main.events[-1] == (
        "Test", "warn", "⚠ Held back deletion of oldset/x.txt")


def test_bgn_lines_produce_no_event(row):
    before = len(row.main.events)
    row.engine._handle_line("[BGN] copying photos/a.jpg")
    assert len(row.main.events) == before


def test_unknown_line_is_passed_through_verbatim(row):
    row.engine._handle_line("some future unison message")
    assert row.main.events[-1] == ("Test", "info", "some future unison message")


# ---------- per-round elapsed time in watch mode (M3) ----------


def test_watch_round_duration_reflects_the_round_not_the_process(row, monkeypatch):
    """A watch that's been running for an hour must not report an hour of
    elapsed time for a round that actually took a few seconds — and a real
    idle gap between the boundary line and the next round's work must not
    be folded into that duration either (that idle gap is exactly what the
    polling fallback's 'Sleeping for 30 seconds' -> next round produces on
    every single round, since the server has no unison-fsmonitor)."""
    t = [10_000.0]
    monkeypatch.setattr(time, "monotonic", lambda: t[0])
    row.engine._last_watch = True
    row.engine.process = QProcess(row)
    row.engine._start_time = t[0] - 3600
    row.engine._round_start_time = t[0] - 3600
    # the previous (hour-old) round ends here
    row.engine._handle_line("Sleeping for 30 seconds...")
    # a real idle gap before the next round's work begins
    t[0] += 3600
    # head of the next round's work
    row.engine._handle_line("Looking for changes")
    # the round's work itself takes a few seconds
    t[0] += 3
    row.engine._handle_line(
        "Synchronization complete at 12:00:00  "
        "(3 items transferred, 0 skipped, 0 failed)")
    message = row.main.events[-1][2]
    m = re.search(r"in (\d+(?:\.\d+)?) s", message)
    assert m, message
    assert float(m.group(1)) < 5


def test_start_logs_the_short_command_summary(row, monkeypatch, tmp_path):
    monkeypatch.setattr(row.engine, "_start_process", lambda proc, args: None)
    row.engine._start_unison(watch=False)
    summary = [m for _p, _l, m in row.main.events if m.startswith("$ unison")]
    assert summary, "no command summary logged"
    assert len(summary[-1]) < 120
    assert "-sshargs" not in summary[-1]


# ---------- compact card ----------


def test_remote_label_drops_the_ssh_uri_noise(row):
    text = row.remote_label.text()
    assert "ssh://" not in text
    assert "dev@" not in text
    assert "example" in text and "/ws/Test" in text


def test_full_uri_survives_in_the_tooltip(row):
    assert "ssh://dev@example:22" in row.remote_label.toolTip()


def test_home_paths_render_with_a_tilde(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", "/home/x")
    r = ProfileRow(StubMain(), {**PROFILE, "local": "/home/x/proj"})
    assert "~/proj" in r.remote_label.text()
    r.engine._retry_timer.stop()
    r.deleteLater()


def test_status_icon_changes_shape_per_state(row):
    """Six states, six distinct pixmaps. Tooltip text alone doesn't prove
    this: running and retry share the colour #f0a24b (STATE_COLORS), so the
    icon *shape* (STATE_ICONS) is their only visual differentiator, and the
    stripe's colour must still track the state too."""
    from unisonmaster.icons import STATE_COLORS

    keys = set()
    for state in ("idle", "connect", "running", "watching", "retry", "error"):
        row._set_status(state)
        pixmap = row.status.pixmap()
        assert not pixmap.isNull()
        keys.add(pixmap.cacheKey())
        assert STATE_COLORS[state] in row.stripe.styleSheet()
    assert len(keys) == 6


def test_progress_and_activity_hide_after_being_shown(row):
    """hide_progress()/_set_activity("") — what sync_engine._clear_progress
    calls when a run finishes — must actually hide widgets that were shown,
    not just widgets that were never shown in the first place."""
    row.show_progress(50, "x")
    row._set_activity("copying foo")
    assert not row.progress_bar.isHidden()
    assert not row.activity_label.isHidden()

    row.hide_progress()
    row._set_activity("")
    assert row.progress_bar.isHidden()
    assert row.activity_label.isHidden()


def test_state_label_still_reports_state(row):
    row._set_status("watching")
    assert "Watching" in row.state_label.full_text()


def test_overflow_menu_has_the_three_entries(row):
    labels = [a.text() for a in row.menu_btn.menu().actions() if a.text()]
    assert any("local folder" in t.lower() for t in labels)
    assert any("command" in t.lower() for t in labels)
    assert any("remove" in t.lower() for t in labels)


def test_delete_is_not_a_bare_button_anymore(row):
    from PySide6.QtWidgets import QPushButton
    texts = [b.text() for b in row.findChildren(QPushButton)]
    assert "Delete" not in texts


def test_copy_command_puts_the_full_argv_on_the_clipboard(row, qapp):
    row._copy_command()
    text = qapp.clipboard().text()
    assert text.startswith("unison ")
    assert "-batch" in text and "-sshargs" in text
    # round trip: shell-splitting the copied text back must reproduce the
    # exact argv build_argv() produced (-sshargs is one argv element with
    # embedded spaces; a naive " ".join() breaks this).
    assert shlex.split(text)[1:] == build_argv(row.profile, watch=False, poll_fallback=False)


def test_copy_command_quotes_ignore_patterns_with_spaces_and_globs(row, qapp):
    row.profile["ignores"] = ["Name *.tmp"]
    row._copy_command()
    text = qapp.clipboard().text()
    assert shlex.split(text)[1:] == build_argv(row.profile, watch=False, poll_fallback=False)
    # the pattern must survive as a single shell token
    assert "'Name *.tmp'" in text or '"Name *.tmp"' in text


def test_secondary_buttons_are_icon_only(row):
    assert row.ignores_btn.text() == ""
    assert row.conflicts_btn.text() == ""
    assert row.ignores_btn.toolTip()
    assert row.conflicts_btn.toolTip()


def test_primary_buttons_keep_their_labels(row):
    assert row.sync_btn.text() == "Sync"
    assert row.watch_btn.text() == "Watch"


def test_pending_badge_still_appears_and_hides(row):
    row.engine._pending_deletions = {("a.txt", "local"), ("b.txt", "remote")}
    row.on_pending_changed()
    assert not row.pending_btn.isHidden()
    assert "2" in row.pending_btn.text()
    row.engine._pending_deletions = set()
    row.on_pending_changed()
    assert row.pending_btn.isHidden()
