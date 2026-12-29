"""The flags, against the real unison binary on throwaway folders."""

import unisonmaster.deletion_guard as dg
from unisonmaster.unison_cmd import build_argv


def _write(root, files):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def test_conflict_is_skipped_then_resolved_with_only_a_hidden_backup(lab):
    _write(lab.a, {"f": "base"})
    assert lab.run(build_argv(lab.profile))[0] == 0
    _write(lab.a, {"f": "local"})
    _write(lab.b, {"f": "remote!"})

    code, out = lab.run(build_argv(lab.profile))
    assert code == 1 and "skipped: f (contents changed on both sides)" in out
    assert (lab.a / "f").read_text() == "local"
    assert (lab.b / "f").read_text() == "remote!"

    assert lab.run(dg.restore_args(lab.profile, "remote", ["f"]))[0] == 0
    # the loser survives as a hidden backup, not as a visible
    # "f (conflict on …)" that the next sync copies to both sides
    assert lab.tree(lab.b) == {"f": "local", ".unison.bak.0.f": "remote!"}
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
    assert (lab.b / ".unison.bak.0.d/x").read_text() == "1"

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
    assert lab.tree(lab.a) == {"f": "edited", ".unison.bak.0.g": "edited", "keep": "k"}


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
