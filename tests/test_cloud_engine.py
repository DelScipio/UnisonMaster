"""Cloud pairs end to end: real rclone between two throwaway folders."""

import os

import pytest
from PySide6.QtWidgets import QMessageBox

import unisonmaster.config as config
import unisonmaster.rclone_cmd as rc
from test_profile_row import StubMain
from unisonmaster.profile_row import ProfileRow


@pytest.fixture
def row(cloud_lab, qapp, monkeypatch):
    r = ProfileRow(StubMain(), cloud_lab.profile)
    r.prompts = []
    monkeypatch.setattr(r, "_open_deletions_dialog", lambda: r.prompts.append("deletions"))
    monkeypatch.setattr(r, "request_wipe_recovery", lambda **_k: r.prompts.append("empty"))
    yield r
    r.watch_btn.setChecked(False)
    r.engine.stop()
    r.engine.wait_stopped()
    r.deleteLater()


def _sync(row, wait_until):
    row.run_sync()
    wait_until(lambda: row.process is None)


def _errors(row):
    return [m for _p, level, m in row.main.events if level == "error"]


def _in_sync(lab):
    return lab.tree(lab.a) == lab.tree(lab.b)


def test_first_sync_merges_and_backs_up_the_older_version(cloud_lab, row, wait_until):
    (cloud_lab.a / "a b é").write_text("1")
    (cloud_lab.a / "skip").write_text("private")
    (cloud_lab.a / "both").write_text("old")
    os.utime(cloud_lab.a / "both", (1_700_000_000, 1_700_000_000))
    cloud_lab.b.mkdir()
    (cloud_lab.b / "both").write_text("newer")
    (cloud_lab.b / "theirs").write_text("2")
    _sync(row, wait_until)
    assert _errors(row) == [] and row.current_state() == "idle" and row.profile["last_sync"]
    assert cloud_lab.tree(cloud_lab.b) == {"a b é": "1", "both": "newer", "theirs": "2"}
    assert cloud_lab.tree(cloud_lab.a) == {**cloud_lab.tree(cloud_lab.b), "skip": "private"}
    kept = list((config.CONFIG_DIR / "rclone/backups").rglob("both"))
    assert [p.read_text() for p in kept] == ["old"]
    assert row.main.events[-1][2].startswith("✓ Synced")


def test_nothing_to_do_is_said_once(cloud_lab, row, wait_until):
    (cloud_lab.a / "f").write_text("1")
    _sync(row, wait_until)
    row.main.events.clear()
    _sync(row, wait_until)
    assert row.main.events[-1][1:] == ("ok", "✓ Already up to date")


def test_deletion_waits_and_can_be_applied(cloud_lab, row, wait_until):
    for name in ("gone", "keep"):
        (cloud_lab.a / name).write_text(name)
    _sync(row, wait_until)
    (cloud_lab.a / "gone").unlink()
    (cloud_lab.a / "new").write_text("n")
    _sync(row, wait_until)
    assert row.engine._pending_deletions == {("gone", "local")}
    assert row.prompts == ["deletions"] and not row.pending_btn.isHidden()
    assert "gone" in cloud_lab.tree(cloud_lab.b) and "new" not in cloud_lab.tree(cloud_lab.b)
    _sync(row, wait_until)
    assert row.prompts == ["deletions"]  # asked once
    row.engine.settle("apply")
    _sync(row, wait_until)
    assert cloud_lab.tree(cloud_lab.b) == {"keep": "keep", "new": "n"} and _in_sync(cloud_lab)
    assert [p.read_text() for p in cloud_lab.backups.rglob("gone")] == ["gone"]
    assert not row.engine._pending_deletions and row.pending_btn.isHidden()


def test_deletion_can_be_undone(cloud_lab, row, wait_until):
    for name in ("gone", "keep"):
        (cloud_lab.a / name).write_text(name)
    _sync(row, wait_until)
    (cloud_lab.b / "gone").unlink()
    _sync(row, wait_until)
    assert row.engine._pending_deletions == {("gone", "remote")}
    row.engine.settle("resync")
    _sync(row, wait_until)
    assert cloud_lab.tree(cloud_lab.b) == {"gone": "gone", "keep": "keep"}
    assert not row.engine._pending_deletions


def test_without_the_guard_deletions_go_through_but_not_most_files(
        cloud_lab, row, wait_until):
    config.save_settings({"deletion_guard": False})
    for name in "abcd":
        (cloud_lab.a / name).write_text(name)
    _sync(row, wait_until)
    (cloud_lab.a / "a").unlink()
    _sync(row, wait_until)
    assert set(cloud_lab.tree(cloud_lab.b)) == set("bcd")
    for name in "bc":
        (cloud_lab.a / name).unlink()
    _sync(row, wait_until)
    assert set(cloud_lab.tree(cloud_lab.b)) == set("bcd")
    assert row.current_state() == "error" and "half" in _errors(row)[-1]


def test_an_emptied_side_never_empties_the_other(cloud_lab, row, wait_until):
    (cloud_lab.a / "f").write_text("1")
    _sync(row, wait_until)
    (cloud_lab.a / "f").unlink()
    _sync(row, wait_until)
    assert row.prompts == ["empty"] and cloud_lab.tree(cloud_lab.b) == {"f": "1"}
    row.engine.settle("resync")
    _sync(row, wait_until)
    assert cloud_lab.tree(cloud_lab.a) == {"f": "1"}


def test_conflict_keeps_both_versions(cloud_lab, row, wait_until):
    (cloud_lab.a / "x.txt").write_text("base")
    (cloud_lab.a / "keep").write_text("k")
    _sync(row, wait_until)
    (cloud_lab.a / "x.txt").write_text("mine")
    (cloud_lab.b / "x.txt").write_text("theirs")
    _sync(row, wait_until)
    assert cloud_lab.tree(cloud_lab.a) == {
        "x.conflict1.txt": "mine", "x.conflict2.txt": "theirs", "keep": "k"}
    assert _in_sync(cloud_lab)
    assert row.engine.conflicts == {"x.txt"} and not row.conflict_btn.isHidden()


def test_a_file_that_fails_is_named_and_the_watch_goes_on(cloud_lab, row, wait_until):
    (cloud_lab.a / "ok").write_text("1")
    (cloud_lab.a / "locked").write_text("1")
    (cloud_lab.a / "locked").chmod(0)
    row.start_watch()
    wait_until(lambda: row.current_state() == "error")
    assert any("locked" in m for m in _errors(row))
    assert row.is_watch_on() and row.engine._retry_timer.isActive()
    assert "last_sync" not in row.profile


@pytest.mark.parametrize("way", ["to_remote", "to_local"])
def test_one_way_never_touches_the_source(cloud_lab, qapp, wait_until, way):
    cloud_lab.b.mkdir()
    source, target = ((cloud_lab.a, cloud_lab.b) if way == "to_remote"
                      else (cloud_lab.b, cloud_lab.a))
    (source / "f").write_text("source")
    (target / "f").write_text("edited!")
    (target / "extra").write_text("x")
    row = ProfileRow(StubMain(), {**cloud_lab.profile, "direction": way})
    _sync(row, wait_until)
    assert _errors(row) == []
    assert cloud_lab.tree(source) == {"f": "source"}
    assert cloud_lab.tree(target) == {"f": "source", "extra": "x"}


def test_watch_checks_again_by_itself(cloud_lab, row, wait_until):
    (cloud_lab.a / "f").write_text("1")
    row.engine.poll_secs = 1
    row.start_watch()
    wait_until(lambda: row.current_state() == "watching")
    lines = len(row.main.events)
    wait_until(lambda: row.process is not None)
    wait_until(lambda: row.process is None)
    assert len(row.main.events) == lines and row.current_state() == "watching"
    (cloud_lab.b / "g").write_text("2")
    wait_until(lambda: (cloud_lab.a / "g").exists())
    row.stop_watch()
    row.engine.wait_stopped()
    wait_until(lambda: row.current_state() == "idle")
    assert not row.engine._retry_timer.isActive()


def test_no_connection_is_calm_and_retried(cloud_lab, row, wait_until, tmp_path):
    fake = tmp_path / "rclone"
    fake.write_text("#!/bin/sh\necho 'dial tcp: lookup x: no such host' >&2\nexit 1\n")
    fake.chmod(0o755)
    row.start_watch()
    row.engine.stop()
    row.engine.wait_stopped()
    real, rc.find_rclone = rc.find_rclone, lambda: str(fake)
    try:
        row.start_watch()
        wait_until(lambda: row.current_state() == "offline")
    finally:
        rc.find_rclone = real
    assert _errors(row) == [] and row.engine._retry_timer.isActive()


def test_expired_sign_in_stops_the_watch_and_says_what_to_do(
        cloud_lab, row, wait_until, tmp_path, monkeypatch):
    fake = tmp_path / "rclone"
    fake.write_text("#!/bin/sh\necho 'invalid_grant: maybe token expired' >&2\nexit 1\n")
    fake.chmod(0o755)
    monkeypatch.setattr(rc, "find_rclone", lambda: str(fake))
    row.start_watch()
    wait_until(lambda: row.current_state() == "error")
    assert "Sign in again" in _errors(row)[-1] and not row.is_watch_on()


def test_the_card_names_the_account(cloud_lab, row):
    assert "Google Drive" in row.remote_label.text()
    assert "Google Drive:My Stuff" in row.remote_label.toolTip()
    assert not row.conflicts_btn.isEnabled()


def test_only_the_deletions_shown_are_applied(cloud_lab, row, wait_until):
    for name in ("shown", "later1", "later2", "later3", "keep"):
        (cloud_lab.a / name).write_text(name)
    _sync(row, wait_until)
    (cloud_lab.a / "shown").unlink()
    _sync(row, wait_until)
    for n in (1, 2, 3):
        (cloud_lab.a / f"later{n}").unlink()
    row.engine.settle("apply")
    _sync(row, wait_until)
    assert set(cloud_lab.tree(cloud_lab.b)) == {"shown", "later1", "later2", "later3", "keep"}
    assert len(row.engine._pending_deletions) == 4 and row.prompts == ["deletions"] * 2
    row.engine.settle("apply")
    _sync(row, wait_until)
    assert cloud_lab.tree(cloud_lab.b) == {"keep": "keep"} and _errors(row) == []


@pytest.mark.parametrize("side", ["a", "b"])
def test_bringing_back_restores_only_what_is_missing(cloud_lab, row, wait_until, side):
    for name in ("d/ gone é", "again", "edited", "keep"):
        path = cloud_lab.a / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(name)
    _sync(row, wait_until)
    here = getattr(cloud_lab, side)
    (here / "d/ gone é").unlink()
    (here / "again").unlink()
    _sync(row, wait_until)
    assert len(row.engine._pending_deletions) == 2
    (here / "again").write_text("new work")
    os.utime(here / "again", (1.5e9, 1.5e9))  # older than the deleted one
    (cloud_lab.a / "edited").write_text("mine")
    (cloud_lab.b / "edited").write_text("theirs")
    row.engine.settle("back")
    _sync(row, wait_until)
    assert _errors(row) == [] and _in_sync(cloud_lab)
    tree = cloud_lab.tree(cloud_lab.a)
    assert tree["d/ gone é"] == "d/ gone é" and tree["again"] == "new work"
    assert tree["edited.conflict1"] == "mine" and tree["edited.conflict2"] == "theirs"


def test_changing_the_ignores_starts_a_new_record(cloud_lab, row, wait_until):
    (cloud_lab.a / "f").write_text("1")
    _sync(row, wait_until)
    row.profile["ignores"] = ["Name skip", "Name other"]
    (cloud_lab.a / "g").write_text("2")
    _sync(row, wait_until)
    assert _errors(row) == [] and row.current_state() == "idle"
    assert cloud_lab.tree(cloud_lab.b) == {"f": "1", "g": "2"}


def test_deletions_dialog_waits_for_a_running_sync(cloud_lab, qapp, wait_until, monkeypatch):
    (cloud_lab.a / "f").write_text("1")
    row = ProfileRow(StubMain(), cloud_lab.profile)
    row.engine._pending_deletions = {("f", "local")}
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a: told.append(a[2]))
    monkeypatch.setattr(QMessageBox, "exec", lambda _box: told.append("asked"))
    row.run_sync()
    row._open_deletions_dialog()
    assert len(told) == 1 and "syncing right now" in told[0]
    wait_until(lambda: row.process is None)
    row.deleteLater()
