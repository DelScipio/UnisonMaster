"""Watch supervisor: retry scheduling, cancellation, and status feedback."""

import time

import pytest
from PySide6.QtCore import QProcess

from unisonmaster.profile_row import ProfileRow


class StubMain:
    def __init__(self):
        self.lines: list[str] = []

    def log(self, text, raw=False):
        self.lines.append(text)

    def report_progress(self, row, pct, detail):
        pass

    def persist(self):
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
def row(qapp):
    main = StubMain()
    r = ProfileRow(main, dict(PROFILE))
    yield r
    r._retry_timer.stop() if hasattr(r, "_retry_timer") else None
    r.deleteLater()


def _fail_watch_process(row):
    """Simulate a watch-mode unison process dying with a nonzero exit."""
    row.watch_btn.setChecked(True)
    row._last_watch = True
    row._stopping = False
    row._start_time = time.monotonic()
    row.process = QProcess(row)
    row._on_finished(1, None)


def test_watch_failure_schedules_single_retry_timer(row):
    _fail_watch_process(row)
    assert row._retry_timer.isActive()
    assert row._retry_timer.isSingleShot()


def test_no_duplicate_retry_chains(row, qapp):
    """The historical bug: a deferred _restart_watch plus a process death
    left two independent restart loops alive. Rescheduling must replace
    the pending retry, so exactly one restart happens."""
    _fail_watch_process(row)

    # retry fires while a manual process is running -> deferred
    row.process = QProcess(row)
    row._restart_watch()
    assert row._retry_timer.isActive()

    # that process dies too -> reschedules; must still be the one timer
    row._on_finished(1, None)
    assert row._retry_timer.isActive()

    starts = []
    row._start_unison = lambda watch: starts.append(watch)
    row._retry_timer.stop()
    row._retry_timer.start(0)  # fire the pending retry now
    for _ in range(10):
        qapp.processEvents()
    assert starts == [True]


def test_stop_watch_cancels_pending_retry(row):
    _fail_watch_process(row)
    assert row._retry_timer.isActive()
    row.stop_watch()
    assert not row._retry_timer.isActive()


def test_retry_state_is_visible_not_green(row):
    _fail_watch_process(row)
    assert "retry" in row.status.toolTip().lower()


def test_connected_line_is_logged(row):
    row._handle_line("Connected [//abc//ws/Test -> //fedora//home/x/Test]")
    assert any("Connected [" in line for line in row.main.lines)


def test_steady_watch_sets_watching_status(row):
    row._last_watch = True
    row.process = QProcess(row)
    row._set_status("running")
    row._handle_line("Waiting for changes from server")
    assert row.status.toolTip() == "Watching for changes"
    row.process = None


def test_poll_round_complete_sets_watching_status(row):
    row._last_watch = True
    row.process = QProcess(row)
    row._set_status("running")
    row._handle_line("Synchronization complete at 01:18:06  (1 item transferred)")
    assert row.status.toolTip() == "Watching for changes"
    row.process = None


def test_start_watch_when_already_watching_logs_a_hint(row):
    row.watch_btn.setChecked(True)
    row.start_watch()
    assert any("already watching" in line for line in row.main.lines)


def test_scan_spinner_lines_are_not_logged(row):
    for ch in "\\|/-":
        row._handle_line(f"{ch} GammaSegmenter/RawSets/_consumed/bs80k/638.jpg")
    assert row.main.lines == []


def test_poll_sleep_chatter_is_not_logged(row):
    row._handle_line("Sleeping for 30 seconds...")
    assert row.main.lines == []


def test_nothing_to_do_is_quiet_in_watch_mode_but_sets_watching(row):
    row._last_watch = True
    row.process = QProcess(row)
    row._set_status("running")
    row._handle_line("Nothing to do: replicas have not changed since last sync.")
    assert row.status.toolTip() == "Watching for changes"
    assert row.main.lines == []
    row.process = None


def test_nothing_to_do_is_logged_for_manual_sync(row):
    row._last_watch = False
    row._handle_line("Nothing to do: replicas have not changed since last sync.")
    assert any("Nothing to do" in line for line in row.main.lines)


# ---------- backoff & fsmonitor fallback ----------


def test_backoff_doubles_and_caps_at_60(row):
    delays = []
    for _ in range(6):
        _fail_watch_process(row)          # fast failure (ran < 120 s)
        delays.append(row._retry_timer.interval() // 1000)
        row._retry_timer.stop()
    assert delays == [5, 10, 20, 40, 60, 60]


def test_backoff_resets_after_healthy_run(row):
    for _ in range(3):
        _fail_watch_process(row)          # escalate the backoff to 40 s
        row._retry_timer.stop()
    row.watch_btn.setChecked(True)
    row._last_watch = True
    row._stopping = False
    row._start_time = time.monotonic() - 300   # ran > 120 s: healthy run
    row.process = QProcess(row)
    row._on_finished(1, None)
    assert row._retry_timer.interval() == 5000  # back to the 5 s floor
    assert row._restart_delay == 5
    row._retry_timer.stop()


def test_fsmonitor_fallback_restarts_immediately_in_poll_mode(row):
    starts = []
    row._start_unison = lambda watch: starts.append(watch)
    row.watch_btn.setChecked(True)
    row._last_watch = True
    row._stopping = False
    row._start_time = time.monotonic()
    row._output_tail = "Fatal error: No file monitoring helper program found"
    row.process = QProcess(row)
    row._on_finished(3, None)
    assert row._poll_fallback is True
    assert starts == [True]               # instant restart, no backoff wait
    assert not row._retry_timer.isActive()


def test_fsmonitor_fallback_triggers_only_once(row):
    starts = []
    row._start_unison = lambda watch: starts.append(watch)
    row._poll_fallback = True             # fallback already engaged
    row.watch_btn.setChecked(True)
    row._last_watch = True
    row._stopping = False
    row._start_time = time.monotonic()
    row._output_tail = "Fatal error: No file monitoring helper program found"
    row.process = QProcess(row)
    row._on_finished(3, None)
    assert starts == []                   # second time: normal retry path
    assert row._retry_timer.isActive()
    row._retry_timer.stop()


def test_poll_fallback_switches_repeat_flag(row, monkeypatch, tmp_path):
    import unisonmaster.unison_cmd as uc
    from unisonmaster.config import DEFAULT_SETTINGS

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(uc, "load_settings", lambda: dict(DEFAULT_SETTINGS))
    row._poll_fallback = False
    assert row._unison_args(watch=True)[-2:] == ["-repeat", "watch"]
    row._poll_fallback = True
    assert row._unison_args(watch=True)[-2:] == ["-repeat", "30"]
    assert "-repeat" not in row._unison_args(watch=False)
