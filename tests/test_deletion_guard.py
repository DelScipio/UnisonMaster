"""Deletion guard: skipped-line parsing, direction, and rerun args."""

import pytest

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


def test_restore_args_forces_the_surviving_side(settings):
    # deleted on remote -> the local copy survives -> force local
    args = dg.restore_args(PROFILE, "remote", ["f1.txt"])
    assert args[args.index("-force") + 1] == LOCAL_ROOT
    assert args[args.index("-path") + 1] == "f1.txt"
    # deleted locally -> the remote copy survives -> force remote
    args = dg.restore_args(PROFILE, "local", ["f1.txt"])
    assert args[args.index("-force") + 1] == REMOTE_ROOT
    assert "-nodeletion" not in args


def test_wipe_recovery_args_force_survivor(settings):
    args = dg.wipe_recovery_args(PROFILE, LOCAL_ROOT)
    assert args[args.index("-force") + 1] == LOCAL_ROOT
    assert "-path" not in args and "-nodeletion" not in args


def test_wipe_delete_all_args_disables_confirmbigdel_once(settings):
    args = dg.wipe_delete_all_args(PROFILE)
    assert "-confirmbigdel=false" in args
    assert "-nodeletion" not in args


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
