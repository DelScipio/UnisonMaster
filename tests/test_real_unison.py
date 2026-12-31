"""The flags, against the real unison binary on throwaway folders."""

import shutil
import subprocess

import pytest

import unisonmaster.deletion_guard as dg
from unisonmaster.unison_cmd import build_argv


def _write(root, files):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def test_conflict_is_skipped_then_resolved_with_only_a_central_backup(lab):
    _write(lab.a, {"f": "base"})
    assert lab.run(build_argv(lab.profile))[0] == 0
    _write(lab.a, {"f": "local"})
    _write(lab.b, {"f": "remote!"})

    code, out = lab.run(build_argv(lab.profile))
    assert code == 1 and "skipped: f (contents changed on both sides)" in out
    assert (lab.a / "f").read_text() == "local"
    assert (lab.b / "f").read_text() == "remote!"

    assert lab.run(dg.restore_args(lab.profile, "remote", ["f"]))[0] == 0
    # the loser survives outside the folder, not as a visible
    # "f (conflict on …)" that the next sync copies to both sides
    assert lab.tree(lab.b) == {"f": "local"}
    assert lab.kept("b") == {"f": "remote!"}
    assert lab.run(build_argv(lab.profile))[0] == 0
    assert lab.tree(lab.a) == {"f": "local"}


def test_applied_deletion_keeps_a_backup_and_restore_brings_the_file_back(lab):
    _write(lab.a, {"keep": "k", "d/x": "1", "e": "2"})
    lab.run(build_argv(lab.profile))
    (lab.a / "d/x").unlink()
    (lab.a / "d").rmdir()
    (lab.a / "e").unlink()

    code, out = lab.run(build_argv(lab.profile))
    assert code == 1
    assert dg.parse_skipped_deletions(out) == ["d", "e"]
    assert (lab.b / "d/x").exists() and (lab.b / "e").exists()

    assert lab.run(dg.apply_deletion_args(lab.profile, ["d"]))[0] == 0
    assert not (lab.b / "d").exists()
    assert lab.tree(lab.b) == {"e": "2", "keep": "k"}
    assert [*lab.kept("b").values()] == ["1"]

    assert lab.run(dg.restore_args(lab.profile, "local", ["e"]))[0] == 0
    assert (lab.a / "e").read_text() == "2"


def test_conflict_with_a_deleted_side_can_be_resolved_either_way(lab):
    _write(lab.a, {"f": "1", "g": "1", "keep": "k"})
    lab.run(build_argv(lab.profile))
    for name in ("f", "g"):
        (lab.b / name).unlink()
    _write(lab.a, {"f": "edited", "g": "edited"})
    code, out = lab.run(build_argv(lab.profile))
    assert code == 1 and "2 skipped" in out

    assert lab.run(dg.restore_args(lab.profile, "remote", ["f"]))[0] == 0
    assert (lab.b / "f").read_text() == "edited"
    assert lab.run(dg.restore_args(lab.profile, "local", ["g"]))[0] == 0
    assert lab.tree(lab.a) == {"f": "edited", "keep": "k"}
    assert lab.kept("a") == {"g": "edited"}


def test_wipe_recovery_refills_the_emptied_side(lab):
    _write(lab.a, {"f": "1", "d/x": "2"})
    lab.run(build_argv(lab.profile))
    for path in (lab.b / "f", lab.b / "d/x"):
        path.unlink()
    (lab.b / "d").rmdir()
    code, out = lab.run(build_argv(lab.profile))
    assert code == 3 and dg.is_replica_wipe(out)

    _wiped, _survivor, args = dg.wipe_recovery_plan(lab.profile, local_empty=False)
    assert lab.run(args)[0] == 0
    assert lab.tree(lab.b) == lab.tree(lab.a) == {"f": "1", "d/x": "2"}


@pytest.mark.skipif(not shutil.which("git"), reason="git is not installed")
def test_applying_deletions_from_a_repack_leaves_git_healthy(lab):
    def git(root, *args):
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=root / "repo", capture_output=True, text=True, timeout=30)

    _write(lab.a, {"repo/f": "1", "keep": "k"})
    git(lab.a, "init", "-q")
    git(lab.a, "add", "f")
    git(lab.a, "commit", "-qm", "one")
    git(lab.a, "branch", "topic/old")
    assert lab.run(build_argv(lab.profile))[0] == 0

    git(lab.b, "branch", "-D", "topic/old")
    git(lab.b, "gc", "-q", "--prune=now")
    held = dg.parse_skipped_deletions(lab.run(build_argv(lab.profile))[1])
    assert any("/objects/" in rel for rel in held)
    assert any("/refs/" in rel for rel in held)
    assert lab.run(dg.apply_deletion_args(lab.profile, held))[0] == 0

    assert not list(lab.a.rglob(".unison.bak*"))
    assert any("/objects/" in rel for rel in lab.kept("a"))
    check = git(lab.a, "fsck", "--full")
    assert check.returncode == 0 and "error" not in check.stderr
    assert git(lab.a, "log", "--format=%s").stdout == "one\n"


def test_hidden_files_and_folders_are_backed_up_too(lab):
    _write(lab.a, {".env": "base", "d/.env": "base", ".gone/x": "gone", "keep": "k"})
    lab.run(build_argv(lab.profile))
    _write(lab.b, {".env": "theirs", "d/.env": "theirs"})
    _write(lab.a, {".env": "edited", "d/.env": "edited"})
    shutil.rmtree(lab.a / ".gone")
    assert lab.run(dg.restore_args(lab.profile, "remote", [".env", "d/.env"]))[0] == 0
    assert lab.run(dg.apply_deletion_args(lab.profile, [".gone"]))[0] == 0
    assert lab.tree(lab.b) == {".env": "edited", "d/.env": "edited", "keep": "k"}
    assert lab.kept("b") == {".env": "theirs", "d/.env": "theirs", ".gone/x": "gone"}


def test_a_pair_never_pushes_out_the_copies_of_another(lab, tmp_path):
    other = {**lab.profile, "local": str(tmp_path / "a2"), "remote": str(tmp_path / "b2"),
             "direction": "to_remote"}
    for root in (tmp_path / "a2", tmp_path / "b2"):
        root.mkdir()
    _write(lab.a, {"notes": "first pair", "keep": "k"})
    lab.run(build_argv(lab.profile))
    (lab.a / "notes").unlink()
    assert lab.run(dg.apply_deletion_args(lab.profile, ["notes"]))[0] == 0
    for n in range(9):  # more than -maxbackups keeps
        _write(tmp_path / "a2", {"notes": "x" * (n + 1)})
        assert lab.run(build_argv(other))[0] == 0
    assert "first pair" in [
        p.read_text() for p in lab.remote_home.rglob("*notes") if p.is_file()]
