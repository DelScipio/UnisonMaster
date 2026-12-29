"""One-way copies, against real unison: a wrong flag here destroys data."""

import os

import pytest

import unisonmaster.deletion_guard as dg
import unisonmaster.unison_cmd as uc
from test_profile_row import StubMain
from unisonmaster.config import DEFAULT_SETTINGS, save_settings
from unisonmaster.profile_row import ProfileRow


@pytest.fixture(params=["to_remote", "to_local"])
def way(request, lab):
    """(lab, source folder, target folder, ~/.unison on the target)"""
    lab.profile["direction"] = request.param
    remote_state, local_state = lab.remote_home / ".unison", lab.a.parent / "unison"
    if request.param == "to_remote":
        return lab, lab.a, lab.b, remote_state
    return lab, lab.b, lab.a, local_state


def _sync(lab):
    return lab.run(uc.build_argv(lab.profile))


def test_two_way_pairs_keep_their_flags(lab):
    before = uc.build_argv(lab.profile)
    assert uc.build_argv({**lab.profile, "direction": "both"}) == before
    assert "-force" not in before


def test_first_sync_between_two_full_folders(way):
    lab, src, dst, state = way
    (src / "f").write_text("source")
    (dst / "f").write_text("target, newer")
    os.utime(src / "f", (1e9, 1e9))
    (src / "only-src").write_text("s")
    (dst / "only-dst").write_text("d")
    before = lab.tree(src)
    assert _sync(lab)[0] in (0, 1)
    assert lab.tree(src) == before
    assert lab.tree(dst) == {"f": "source", "only-src": "s", "only-dst": "d"}
    kept = [p for p in (state / "backup").rglob("*") if p.is_file()]
    assert [p.read_text() for p in kept] == ["target, newer"]


@pytest.mark.parametrize("guard", [True, False])
def test_later_changes_never_reach_the_source_and_nothing_is_deleted(way, guard):
    lab, src, dst, _state = way
    save_settings({**DEFAULT_SETTINGS, "deletion_guard": guard})
    for name in ("edited-dst", "edited-both", "gone-src", "gone-dst", "same", "gone-src-edited"):
        (src / name).write_text("1")
    assert _sync(lab)[0] == 0
    (dst / "edited-dst").write_text("target edit")
    (src / "edited-both").write_text("source edit")
    (dst / "edited-both").write_text("target edit!")
    (src / "gone-src").unlink()
    (src / "gone-src-edited").unlink()
    (dst / "gone-src-edited").write_text("target edit")
    (dst / "gone-dst").unlink()
    (dst / "new-dst").write_text("n")
    before = lab.tree(src)
    _sync(lab)
    assert lab.tree(src) == before
    assert lab.tree(dst) == {
        "edited-dst": "1", "edited-both": "source edit", "gone-src": "1",
        "gone-dst": "1", "same": "1", "gone-src-edited": "target edit", "new-dst": "n"}


def test_emptied_source_stops_the_copy(way):
    lab, src, dst, _state = way
    for name in ("f", "g"):
        (src / name).write_text(name)
    assert _sync(lab)[0] == 0
    for name in ("f", "g"):
        (src / name).unlink()
    code, out = _sync(lab)
    assert code == 3 and dg.is_replica_wipe(out)
    assert lab.tree(dst) == {"f": "f", "g": "g"}


def test_extras_on_the_target_are_no_warning(lab, qapp, wait_until):
    lab.profile["direction"] = "to_remote"
    (lab.a / "f").write_text("1")
    (lab.b / "extra").write_text("1")
    row = ProfileRow(StubMain(), lab.profile)
    row.run_sync()
    wait_until(lambda: row.process is None)
    assert row.current_state() == "idle"
    assert row.pending_btn.isHidden() and row._deletions_dlg is None
    messages = [m for _p, level, m in row.main.events]
    assert "Left alone: 1 item found only on example" in messages
    assert not any(level in ("warn", "error") for _p, level, _m in row.main.events)
    assert not row.conflicts_btn.isEnabled()
    row.deleteLater()


def test_unknown_direction_never_runs(lab, qapp):
    """A newer version may add modes: guessing two-way could delete files."""
    row = ProfileRow(StubMain(), {**lab.profile, "direction": "mirror"})
    row.run_sync()
    assert row.process is None and row.current_state() == "error"
    assert "does not know" in row.main.events[-1][2]
    row._copy_command()  # must not hand out a command either
    assert "does not know" in row.main.lines[-1]
    row.deleteLater()


def test_one_way_watch_undoes_target_edits_but_keeps_extras(way, qapp, wait_until):
    lab, src, dst, _state = way
    (src / "f").write_text("source")
    row = ProfileRow(StubMain(), lab.profile)
    row.start_watch()
    wait_until(lambda: row.current_state() == "watching")
    (dst / "f").write_text("target edit")
    wait_until(lambda: (dst / "f").read_text() == "source")
    (dst / "extra").write_text("x")
    (src / "new").write_text("n")
    wait_until(lambda: (dst / "new").exists())
    (src / "f").unlink()
    (src / "last").write_text("l")
    wait_until(lambda: (dst / "last").exists())
    assert lab.tree(src) == {"new": "n", "last": "l"}
    assert lab.tree(dst) == {"f": "source", "extra": "x", "new": "n", "last": "l"}
    assert not row.engine._pending_deletions
    row.stop()
    row.engine.wait_stopped()
    row.deleteLater()
