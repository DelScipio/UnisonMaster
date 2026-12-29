"""The sync engine driving real unison processes on throwaway folders."""

import os
import signal
from pathlib import Path

import pytest

from test_profile_row import StubMain
from unisonmaster.profile_row import ProfileRow

REFUSED = "ssh: connect to host example port 22: Connection refused\n"


@pytest.fixture
def row(lab, qapp, monkeypatch):
    r = ProfileRow(StubMain(), lab.profile)
    monkeypatch.setattr(r, "_open_deletions_dialog", lambda: None)
    yield r
    r.watch_btn.setChecked(False)
    r.engine.stop()
    r.engine.wait_stopped()
    r.deleteLater()


def _errors(row):
    return [m for _p, level, m in row.main.events if level == "error"]


def _sync(row, wait_until):
    row.run_sync()
    wait_until(lambda: row.process is None)


def test_sync_logs_plain_lines_only(lab, row, wait_until):
    (lab.a / "f").write_text("1")
    _sync(row, wait_until)
    assert (lab.b / "f").read_text() == "1"
    assert row.current_state() == "idle" and row.profile["last_sync"]
    messages = [m for _p, _l, m in row.main.events]
    assert messages[1] == "Connected to example"
    assert messages[2].startswith("First sync of this pair")
    assert "↑ Copied f" in messages
    assert messages[-1].startswith("✓ Synced — 1 item")
    assert not any("archive" in m or "---->" in m for m in messages)


def test_conflict_is_a_state_to_settle_not_a_failure(lab, row, wait_until):
    (lab.a / "f").write_text("local")
    (lab.b / "f").write_text("remote!")
    _sync(row, wait_until)
    assert row.engine.conflicts == {"f"}
    assert row.current_state() == "idle"
    assert _errors(row) == []


def test_failed_item_is_red_and_not_counted_as_synced(lab, row, wait_until):
    (lab.a / "f").write_text("1")
    lab.b.chmod(0o500)
    try:
        _sync(row, wait_until)
    finally:
        lab.b.chmod(0o700)
    assert row.current_state() == "error"
    assert any("1 failed" in m for m in _errors(row))
    assert "last_sync" not in row.profile


def test_watch_reports_a_held_deletion_as_it_happens(lab, row, wait_until):
    for name in ("f", "keep"):
        (lab.a / name).write_text("1")
    row.start_watch()
    wait_until(lambda: row.current_state() == "watching")
    (lab.b / "f").unlink()
    # nothing else changes afterwards, so unison prints nothing more
    wait_until(lambda: row.engine._pending_deletions == {("f", "remote")})
    (lab.a / "f").write_text("edited here, still deleted there")
    wait_until(lambda: "f" in row.engine.conflicts)


def test_stop_is_not_a_failure(lab, row, wait_until):
    row.start_watch()
    wait_until(lambda: row.current_state() == "watching")
    row.stop_watch()
    wait_until(lambda: row.process is None)
    assert row.current_state() == "idle"
    assert _errors(row) == []


def test_offline_server_is_calm_and_the_watch_resumes_alone(lab, row, wait_until):
    lab.fail_file.write_text(REFUSED)
    row.start_watch()
    wait_until(lambda: row.current_state() == "offline")
    for _ in range(3):  # further attempts add nothing to the log
        row.engine._retry_timer.stop()
        row.engine._restart_watch()
        wait_until(lambda: row.process is None)
        assert row.current_state() == "offline"
    messages = [m for _p, _l, m in row.main.events]
    assert len(messages) == 2  # the command, and one line about the server
    assert "offline or out of reach (Connection refused)" in messages[1]
    assert row.main.events[1][1] == "warn"
    assert row.watch_btn.isChecked()

    lab.fail_file.unlink()
    row.engine._retry_timer.start(0)
    wait_until(lambda: row.current_state() == "watching")
    assert "Connected to example" in row.main.lines


def test_manual_sync_with_the_server_off_does_not_retry(lab, row, wait_until):
    lab.fail_file.write_text(REFUSED)
    _sync(row, wait_until)
    assert row.state_label.full_text() == "Offline"
    assert not row.engine._retry_timer.isActive()
    assert _errors(row) == []


@pytest.mark.parametrize("said, told", [
    ("dev@example: Permission denied (publickey,password).\n", "refused the login"),
    ("sh: line 1: exec: sshpass: not found\n", "sshpass"),
])
def test_real_problems_stop_the_watch_in_red(lab, row, wait_until, said, told):
    lab.fail_file.write_text(said)
    row.start_watch()
    wait_until(lambda: row.process is None)
    assert row.current_state() == "error"
    assert not row.watch_btn.isChecked() and not row.engine._retry_timer.isActive()
    assert told in _errors(row)[-1]


@pytest.mark.parametrize("change, told", [
    ({"servercmd": "/opt/none/unison"}, "Unison was not found on example"),
    ({"ignores": ["node_modules"]}, "ignore pattern “node_modules”"),
    ({"remote": "/no/such/parent/x"}, "/no/such/parent/x cannot be opened on example"),
    ({"local": "/no/such/folder"}, "/no/such/folder does not exist"),
])
def test_configuration_mistakes_are_explained(lab, row, wait_until, change, told):
    row.profile.update(change)
    row.start_watch()
    wait_until(lambda: row.process is None)
    assert row.current_state() == "error" and not row.watch_btn.isChecked()
    assert told in _errors(row)[-1]


def test_missing_unison_is_explained(row, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    row.start_watch()
    assert "Unison is not installed on this computer" in _errors(row)[-1]
    assert not row.watch_btn.isChecked()


def test_watch_asked_for_during_a_sync_starts_after_it(lab, row, wait_until):
    row.run_sync()
    row.watch_btn.click()
    assert row.watch_btn.isChecked()
    wait_until(lambda: row.current_state() == "watching")


def test_lost_connection_retries_without_red_lines(lab, row, wait_until):
    row.start_watch()
    wait_until(lambda: row.current_state() == "watching")
    # what unison sees when ssh gives up: its ssh child (here: all of the
    # "server") is gone
    children = f"/proc/{row.process.processId()}/task/{row.process.processId()}/children"
    for pid in Path(children).read_text().split():
        if b"-server" in Path(f"/proc/{pid}/cmdline").read_bytes():
            os.kill(int(pid), signal.SIGKILL)
    wait_until(lambda: row.current_state() == "retry")
    assert row.engine._retry_timer.isActive()
    assert _errors(row) == []


def test_no_restart_while_a_dialog_holds_the_pair(lab, row, wait_until):
    row.engine.hold()
    row.start_watch()
    assert row.process is None and row.watch_btn.isChecked()
    row.engine._restart_watch()  # a retry firing meanwhile
    assert row.process is None
    row.engine._retry_timer.stop()
    row.engine.release()
    wait_until(lambda: row.current_state() == "watching")


def test_accented_names_split_across_reads_stay_whole(row):
    class Chunks:
        parts = ["  skipped: ação (would delete a file with nodeletion set)\n".encode()[:12],
                 "  skipped: ação (would delete a file with nodeletion set)\n".encode()[12:]]

        def readAllStandardOutput(self):
            return self.parts.pop(0)

    proc = Chunks()
    row.engine._on_output(proc)
    row.engine._on_output(proc)
    assert row.engine._held_deletions == ["ação"]


def test_removing_a_pair_cancels_its_pending_retry(lab, row, wait_until, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    lab.fail_file.write_text(REFUSED)
    row.start_watch()
    wait_until(lambda: row.engine._retry_timer.isActive())
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)
    row.main.remove_row = lambda _row: None
    row.delete_profile()
    assert not row.engine._retry_timer.isActive()


def test_editing_a_watched_pair_restarts_it_on_the_new_settings(
        lab, row, wait_until, tmp_path):
    row.start_watch()
    wait_until(lambda: row.current_state() == "watching")
    first = row.process
    row.engine.conflicts = {"from the old folder"}
    other = tmp_path / "other"
    other.mkdir()
    row._apply_changes({**row.profile, "local": str(other), "future": 1})
    wait_until(lambda: row.current_state() == "watching")
    assert row.process is not first
    (other / "n").write_text("1")
    wait_until(lambda: (lab.b / "n").exists())
    assert row.engine.conflicts == set()
    assert row.profile["future"] == 1


def test_renaming_a_watched_pair_does_not_interrupt_it(lab, row, wait_until):
    row.start_watch()
    wait_until(lambda: row.current_state() == "watching")
    running = row.process
    row._apply_changes({**row.profile, "name": "New name"})
    assert row.process is running


def test_sync_button_stops_a_running_sync(lab, row, wait_until):
    row.sync_btn.click()
    assert row.sync_btn.text() == "Stop" and row.sync_btn.isEnabled()
    row.sync_btn.click()
    wait_until(lambda: row.process is None)
    assert row.sync_btn.text() == "Sync" and row.current_state() == "idle"


def test_stopping_mid_transfer_leaves_no_partial_copies(lab, row, wait_until):
    (lab.a / "big").mkdir()
    with open(lab.a / "big/file", "wb") as f:
        f.truncate(2_000_000_000)
    row.run_sync()
    wait_until(lambda: any(lab.b.iterdir()))
    row.stop()
    wait_until(lambda: row.process is None)
    # unison keeps the folder and the files it had finished, nothing half-done
    assert [p for p in lab.b.rglob("*") if p.is_file()] == []
