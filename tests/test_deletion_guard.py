"""Deletion guard: skipped-line parsing, direction, and rerun args."""

import pytest
from PySide6.QtWidgets import QFrame, QMessageBox, QPushButton

import unisonmaster.deletion_guard as dg
import unisonmaster.unison_cmd as uc
from unisonmaster.config import DEFAULT_SETTINGS

PROFILE = {
    "name": "Docs",
    "local": "/home/x/Docs",
    "user": "dev",
    "host": "example",
    "port": 2222,
    "remote": "/srv/docs",
    "ignores": [],
}

LOCAL_ROOT = "/home/x/Docs"
REMOTE_ROOT = "ssh://dev@example:2222//srv/docs"

SAMPLE = """\
Synchronization complete at 10:54:44  (0 items transferred, 2 skipped, 0 failed)
  skipped: f1.txt (would delete a file with nodeletion or nodeletionpartial set)
  skipped: sub/dir1 (would delete a file with nodeletion or nodeletionpartial set)
  skipped: conflicted.txt (conflicting updates)
  skipped: f1.txt (would delete a file with nodeletion or nodeletionpartial set)
"""


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    current = dict(DEFAULT_SETTINGS)
    monkeypatch.setattr(uc, "load_settings", lambda: current)
    return current


def test_parse_skipped_deletions_dedupes_and_ignores_other_skip_reasons():
    assert dg.parse_skipped_deletions(SAMPLE) == ["f1.txt", "sub/dir1"]


def test_skipped_deletion_path_single_line():
    line = "  skipped: a b/c.txt (would delete a file with nodeletion or nodeletionpartial set)"
    assert dg.skipped_deletion_path(line) == "a b/c.txt"
    assert dg.skipped_deletion_path("skipped: x (conflicting updates)") is None
    assert dg.skipped_deletion_path("Propagating updates") is None


def test_is_replica_wipe():
    assert dg.is_replica_wipe(
        "The root of one of the replicas has been completely emptied.\nAborting..."
    )
    assert not dg.is_replica_wipe("Synchronization complete")


def test_deletion_direction(tmp_path):
    (tmp_path / "kept.txt").write_text("x")
    assert dg.deletion_direction(str(tmp_path), "kept.txt") == "remote"
    assert dg.deletion_direction(str(tmp_path), "gone.txt") == "local"


def test_apply_deletion_args_has_paths_and_no_nodeletion(settings):
    args = dg.apply_deletion_args(PROFILE, ["f1.txt", "sub/dir1"])
    assert args[:4] == [LOCAL_ROOT, REMOTE_ROOT, "-batch", "-auto"]
    assert "-nodeletion" not in args
    assert args.count("-path") == 2
    assert "f1.txt" in args and "sub/dir1" in args


def test_apply_deletion_args_disables_confirmbigdel(settings):
    # applying a held whole-directory deletion must not abort on unison's
    # big-delete safety (exit 3): the user already reviewed the held items
    # and explicitly chose to propagate the deletion
    args = dg.apply_deletion_args(PROFILE, ["DataSetGenerator/state"])
    assert "-confirmbigdel=false" in args
    assert "-nodeletion" not in args


def test_restore_args_forces_the_surviving_side(settings):
    # deleted on remote -> the local copy survives -> force local
    args = dg.restore_args(PROFILE, "remote", ["f1.txt"])
    assert args[args.index("-force") + 1] == LOCAL_ROOT
    assert args[args.index("-path") + 1] == "f1.txt"
    # deleted locally -> the remote copy survives -> force remote
    args = dg.restore_args(PROFILE, "local", ["f1.txt"])
    assert args[args.index("-force") + 1] == REMOTE_ROOT


def test_restore_args_rejects_bogus_direction(settings):
    with pytest.raises(ValueError):
        dg.restore_args(PROFILE, "sideways", ["f1.txt"])


def test_wipe_recovery_args_force_survivor(settings):
    args = dg.wipe_recovery_args(PROFILE, LOCAL_ROOT, REMOTE_ROOT)
    assert args[args.index("-force") + 1] == LOCAL_ROOT
    assert "-path" not in args


def test_wipe_recovery_args_disables_confirmbigdel_and_guards_wiped_root(settings):
    # correct case: local survived, remote was wiped -> restore INTO remote
    args = dg.wipe_recovery_args(PROFILE, LOCAL_ROOT, REMOTE_ROOT)
    assert "-confirmbigdel=false" in args
    assert args[args.index("-nodeletion") + 1] == REMOTE_ROOT
    # the flip side: remote survived, local was wiped -> restore INTO local
    args = dg.wipe_recovery_args(PROFILE, REMOTE_ROOT, LOCAL_ROOT)
    assert "-confirmbigdel=false" in args
    assert args[args.index("-nodeletion") + 1] == LOCAL_ROOT


def test_wipe_recovery_plan_local_wiped_forces_remote_survivor(settings):
    wiped, survivor, args = dg.wipe_recovery_plan(PROFILE, local_empty=True)
    assert wiped == "local"
    assert survivor == REMOTE_ROOT
    assert args[args.index("-force") + 1] == REMOTE_ROOT
    assert "-confirmbigdel=false" in args
    # restoring INTO the wiped (local) root: that's the guarded one
    assert args[args.index("-nodeletion") + 1] == LOCAL_ROOT


def test_wipe_recovery_plan_remote_wiped_forces_local_survivor(settings):
    wiped, survivor, args = dg.wipe_recovery_plan(PROFILE, local_empty=False)
    assert wiped == "remote"
    assert survivor == LOCAL_ROOT
    assert args[args.index("-force") + 1] == LOCAL_ROOT
    assert "-confirmbigdel=false" in args
    assert args[args.index("-nodeletion") + 1] == REMOTE_ROOT


def test_wipe_delete_all_args_disables_confirmbigdel_once(settings):
    args = dg.wipe_delete_all_args(PROFILE)
    assert "-confirmbigdel=false" in args
    assert "-nodeletion" not in args


def test_destructive_reruns_keep_versioned_copies(settings):
    # -force restores and approved applies preserve the loser in its own
    # side's backup_dir(); no absolute path is ever sent to the remote host
    for args in (dg.apply_deletion_args(PROFILE, ["f1.txt"]),
                 dg.restore_args(PROFILE, "remote", ["f1.txt"]),
                 dg.wipe_recovery_args(PROFILE, LOCAL_ROOT, REMOTE_ROOT),
                 dg.wipe_delete_all_args(PROFILE)):
        assert args[args.index("-backuploc") + 1] == "central"
        assert args[args.index("-backupdir") + 1] == uc.backup_dir(PROFILE)

def test_resolution_jobs_apply_is_one_run_without_force(settings):
    deletions = {"f1.txt": "remote", "old/": "local"}
    jobs = dg.resolution_jobs(PROFILE, deletions, "apply", ["f1.txt", "old/"])
    assert len(jobs) == 1
    assert "-force" not in jobs[0]
    assert jobs[0].count("-path") == 2


def test_resolution_jobs_restore_groups_by_direction(settings):
    deletions = {"f1.txt": "remote", "f2.txt": "remote", "g.txt": "local"}
    jobs = dg.resolution_jobs(
        PROFILE, deletions, "restore", ["f1.txt", "f2.txt", "g.txt"])
    forces = sorted(job[job.index("-force") + 1] for job in jobs)
    assert forces == sorted([LOCAL_ROOT, REMOTE_ROOT])
    remote_job = next(j for j in jobs if j[j.index("-force") + 1] == LOCAL_ROOT)
    assert remote_job.count("-path") == 2


def test_paths_of_recovers_rels_from_path_flags():
    args = ["root1", "root2", "-batch", "-path", "a.txt", "-path", "b/c.txt"]
    assert dg._paths_of(args) == ["a.txt", "b/c.txt"]


# ---------- DeletionsDialog job-queue / partial-failure recovery (I4) ----------


class StubMain:
    def __init__(self):
        self.lines: list[str] = []

    def log(self, text, raw=False, level="info"):
        self.lines.append(text)


class _StubCheckable:
    def isChecked(self):
        return False


class StubEngine:
    def __init__(self):
        self.held = 0

    def is_busy(self):
        return False

    def is_held(self):
        return False

    def wait_stopped(self):
        pass

    def hold(self):
        self.held += 1

    def release(self):
        self.held -= 1


class StubRow(QFrame):
    """Minimal stand-in for ProfileRow: just what DeletionsDialog touches.
    Must be a real QWidget since DeletionsDialog passes it as the QDialog
    parent."""

    def __init__(self):
        super().__init__()
        self.profile = dict(PROFILE)
        self.main = StubMain()
        self.process = None
        self.watch_btn = _StubCheckable()
        self.engine = StubEngine()
        self.start_watch_calls = 0
        self.handled: list[list[str]] = []

    def display_name(self):
        return "Docs"

    def stop_watch(self):
        pass

    def start_watch(self):
        self.start_watch_calls += 1

    def deletions_handled(self, rels):
        self.handled.append(list(rels))


@pytest.fixture
def dialog(qapp, settings):
    row = StubRow()
    deletions = {"f1.txt": "remote", "f2.txt": "remote", "g.txt": "local"}
    dlg = dg.DeletionsDialog(row, deletions)
    yield dlg, row
    dlg.deleteLater()


def _run_jobs(monkeypatch, dlg, codes):
    """Drive _next_job/_job_done with scripted exit codes, one per job,
    without spawning a real QProcess."""
    results = iter(codes)

    def fake_run_unison_job(parent, profile, main, args, on_done):
        on_done(next(results))
        return None

    monkeypatch.setattr(dg, "run_unison_job", fake_run_unison_job)


def test_restore_all_succeeds_clears_all_cards_and_calls_deletions_handled(monkeypatch, dialog):
    dlg, row = dialog
    _run_jobs(monkeypatch, dlg, [0, 0])  # both direction-jobs succeed
    dlg._run("restore", list(dlg.deletions))
    assert dlg.deletions == {}
    assert dlg._widgets == {}
    assert sorted(sum(row.handled, [])) == ["f1.txt", "f2.txt", "g.txt"]


def test_partial_failure_keeps_completed_jobs_resolved_and_failed_ones_visible(monkeypatch, dialog):
    """I4: 'Restore all' spans two jobs (remote-survivor for f1/f2,
    local-survivor for g.txt). If the second job fails, the first job's
    rels must still be recognised as resolved: cards removed, dict
    pruned, and row.deletions_handled called for f1/f2 -- while g.txt
    (the failed job) stays visible."""
    dlg, row = dialog
    _run_jobs(monkeypatch, dlg, [0, 1])  # first job ok, second job fails
    dlg._run("restore", list(dlg.deletions))
    assert "f1.txt" not in dlg.deletions and "f2.txt" not in dlg.deletions
    assert "g.txt" in dlg.deletions
    assert "f1.txt" not in dlg._widgets and "f2.txt" not in dlg._widgets
    assert "g.txt" in dlg._widgets
    assert row.handled == [["f1.txt", "f2.txt"]]
    assert any("failed" in line for line in row.main.lines)


def test_first_job_failure_calls_deletions_handled_with_nothing(monkeypatch, dialog):
    dlg, row = dialog
    _run_jobs(monkeypatch, dlg, [1, 0])  # first job fails outright
    dlg._run("restore", list(dlg.deletions))
    assert set(dlg.deletions) == {"f1.txt", "f2.txt", "g.txt"}
    assert row.handled == []


def test_apply_all_success_removes_every_card_in_one_job(monkeypatch, dialog):
    dlg, row = dialog
    _run_jobs(monkeypatch, dlg, [0])  # apply is always a single job
    dlg._run("apply", list(dlg.deletions))
    assert dlg.deletions == {}
    assert row.handled == [["f1.txt", "f2.txt", "g.txt"]]


def test_finish_run_restarts_watch_that_was_paused_for_the_rerun(monkeypatch, dialog):
    dlg, row = dialog
    row.watch_btn = type("W", (), {"isChecked": lambda self: True})()
    _run_jobs(monkeypatch, dlg, [0, 0])
    dlg._run("restore", list(dlg.deletions))
    assert row.start_watch_calls == 1


# ---------- with real unison ----------


def _held_dialog(lab, wait_until, names):
    from test_profile_row import StubMain as RowMain
    from unisonmaster.profile_row import ProfileRow

    for name in (*names, "keep"):
        (lab.a / name).write_text(name)
    row = ProfileRow(RowMain(), lab.profile)
    row.run_sync()
    wait_until(lambda: row.process is None)
    for name in names:
        (lab.b / name).unlink()
    row.run_sync()
    wait_until(lambda: row._deletions_dlg is not None)
    return row, row._deletions_dlg


def test_dialog_restores_and_applies_for_real(lab, wait_until):
    row, dlg = _held_dialog(lab, wait_until, ["back", "gone"])
    wait_until(lambda: row.process is None)
    dlg._run("restore", ["back"])
    assert row.engine.is_busy()  # nothing else may touch the pair meanwhile
    wait_until(lambda: dlg._proc is None)
    assert (lab.b / "back").read_text() == "back"
    dlg._run("apply", ["gone"])
    wait_until(lambda: not dlg.deletions)
    assert not (lab.a / "gone").exists()
    assert lab.kept("a") == {"gone": "gone"}
    assert "gone" not in str(lab.tree(lab.a))
    assert not row.engine.is_busy()
    row.deleteLater()


def test_job_that_cannot_start_releases_the_dialog(lab, wait_until, monkeypatch, tmp_path):
    row, dlg = _held_dialog(lab, wait_until, ["f"])
    wait_until(lambda: row.process is None)
    monkeypatch.setenv("PATH", str(tmp_path))
    dlg._run("apply", ["f"])
    wait_until(lambda: not row.engine.is_busy())
    assert "f" in dlg.deletions and all(b.isEnabled() for b in dlg._buttons)
    row.deleteLater()


def test_open_dialog_gains_new_deletions_and_caps_its_cards(dialog, monkeypatch):
    dlg, _row = dialog
    monkeypatch.setattr(dg, "MAX_CARDS", 4)
    dlg.add_deletions({f"n{i}": "local" for i in range(5)})
    assert len(dlg.deletions) == 8 and len(dlg._widgets) == 4
    assert "4 more" in dlg.more_label.text()


def test_accepting_a_wipe_keeps_copies(lab):
    for name in ("f", "g"):
        (lab.a / name).write_text(name)
    lab.run(uc.build_argv(lab.profile))
    for name in ("f", "g"):
        (lab.a / name).unlink()
    assert lab.run(dg.wipe_delete_all_args(lab.profile))[0] == 0
    assert lab.tree(lab.b) == {}
    assert lab.kept("b") == {"f": "f", "g": "g"}


def test_restore_leaves_a_file_created_again_meanwhile(lab, wait_until):
    row, dlg = _held_dialog(lab, wait_until, ["again", "gone"])
    wait_until(lambda: row.process is None)
    (lab.b / "again").write_text("new work")
    dlg._run("restore", ["again", "gone"])
    wait_until(lambda: dlg._proc is None)
    assert lab.tree(lab.b) == {"again": "new work", "gone": "gone", "keep": "keep"}
    assert any("left alone" in line and "again" in line for line in row.main.lines)
    row.run_sync()
    wait_until(lambda: row.process is None)
    assert (lab.a / "again").read_text() == "new work"
    row.deleteLater()


def test_folder_replaced_by_a_link_is_not_a_plain_deletion(lab, wait_until, monkeypatch, tmp_path):
    from test_profile_row import StubMain as RowMain
    from unisonmaster.profile_row import ProfileRow

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (lab.a / "data").mkdir()
    for name in ("data/x", "gone", "keep"):
        (lab.a / name).write_text(name)
    row = ProfileRow(RowMain(), lab.profile)
    row.run_sync()
    wait_until(lambda: row.process is None)
    (lab.a / "data/x").unlink()
    (lab.a / "data").rmdir()
    (lab.a / "data").symlink_to(elsewhere)
    (lab.a / "gone").unlink()
    row.run_sync()
    wait_until(lambda: row._deletions_dlg is not None)
    wait_until(lambda: row.process is None)
    dlg = row._deletions_dlg
    assert dlg.deletions == {"data": "local", "gone": "local"}  # not "deleted on the server"

    asked = []
    answer = QMessageBox.StandardButton.Cancel
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: asked.append(a[2]) or answer)

    def click(text, card=None):
        root = dlg._widgets[card] if card else dlg
        next(b for b in root.findChildren(QPushButton) if b.text() == text).click()
        wait_until(lambda: dlg._proc is None)

    click("Restore all")  # leaves out what has to be decided one by one
    assert (lab.a / "gone").exists() and (lab.a / "data").is_symlink()
    assert (lab.b / "data/x").read_text() == "data/x" and list(dlg.deletions) == ["data"]
    click("Restore", "data")
    assert "taken the place" in asked[-1] and (lab.a / "data").is_symlink()
    answer = QMessageBox.StandardButton.Yes
    click("Restore", "data")
    assert not (lab.a / "data").is_symlink() and (lab.a / "data/x").read_text() == "data/x"
    assert (lab.b / "data/x").exists() and not (lab.b / "data").is_symlink()
    row.deleteLater()


def test_no_second_unison_while_another_dialog_uses_the_pair(lab, wait_until, monkeypatch):
    row, dlg = _held_dialog(lab, wait_until, ["f"])
    wait_until(lambda: row.process is None)
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a: told.append(a[2]))
    row.engine.hold()            # e.g. "Copy everything back" is running
    row.watch_btn.setChecked(True)
    dlg._run("restore", ["f"])
    assert dlg._proc is None and told and row.engine._on_hold
    row.watch_btn.setChecked(False)
    row.engine.release()
    row.deleteLater()


@pytest.mark.parametrize("busy", ["deletions", "paused", "recovery"])
def test_stop_all_keeps_the_watch_off(lab, wait_until, monkeypatch, busy):
    from unisonmaster.main_window import MainWindow

    row, dlg = _held_dialog(lab, wait_until, ["f"])
    wait_until(lambda: row.process is None)
    started = []
    monkeypatch.setattr(row.engine, "_start_unison", lambda watch: started.append(watch))
    window = type("W", (), {"rows": [row]})()
    row.watch_btn.setChecked(True)
    if busy == "deletions":
        dlg._run("restore", ["f"])
        MainWindow.stop_all(window)
        wait_until(lambda: dlg._proc is None)
        assert "f" in dlg.deletions  # stopped, not done
    elif busy == "paused":  # the Conflicts dialog, closed after Stop all in the tray
        with row._paused():
            MainWindow.stop_all(window)
    else:
        row.watch_btn.setChecked(False)
        monkeypatch.setattr(QMessageBox, "exec", lambda _box: 0)
        monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: next(
            b for b in box.buttons() if b.text() == "Copy everything back"))
        dg.offer_wipe_recovery(row, resume_watch=True)
        MainWindow.stop_all(window)
        wait_until(lambda: not row.engine.is_busy())
    assert started == [] and not row.is_watch_on() and not row.engine.is_busy()
    row.deleteLater()
