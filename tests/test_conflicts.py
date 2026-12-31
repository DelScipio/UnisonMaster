"""Conflicts dialog: listing parser, and resolution with real unison."""

import os

import pytest
from PySide6.QtWidgets import QMessageBox

import unisonmaster.conflicts as cf
from test_profile_row import StubMain
from unisonmaster.profile_row import ProfileRow

# captured from unison 2.54.0: the first entry shares its line with the prompt
LISTING = (
    "local          server             \n"
    "new file <-?-> new file    lead  [] L  new file <-?-> new file    lead  \n"
    "  new file <-?-> new file   a <-?-> b  \n"
    "  changed  <-?-> deleted    dir data  \n"
    "  new file <-?-> new file   notes [x].txt  \n"
    "  props    <-?-> props      src [old]/f.txt  \n"
    "           <---- new file   notes/onlyremote  \n"
    "  new file ---->            onlylocal  \n"
    "new file <-?-> new file    lead  [] q\n"
)


def test_paths_are_taken_whole():
    # "notes [x].txt" used to be cut to "notes": resolving it would have
    # forced one side of the whole notes/ folder
    assert cf.parse_conflicts(LISTING) == {
        " lead": ("new file", "new file"),
        "a <-?-> b": ("new file", "new file"),
        "dir data": ("changed", "deleted"),
        "notes [x].txt": ("new file", "new file"),
        "src [old]/f.txt": ("props", "props"),
    }


@pytest.fixture
def row(lab, qapp):
    r = ProfileRow(StubMain(), lab.profile)
    yield r
    r.deleteLater()


def _settled(dlg, wait_until):
    wait_until(lambda: "…" not in dlg.info.text())


def _scan(row, wait_until):
    dlg = cf.ConflictsDialog(row)
    _settled(dlg, wait_until)
    return dlg


def test_resolving_one_file_leaves_its_lookalikes_alone(lab, row, wait_until):
    (lab.a / "notes").mkdir()
    (lab.a / "notes/x.txt").write_text("mine")
    (lab.b / "notes").mkdir()
    (lab.b / "notes/x.txt").write_text("theirs")
    (lab.a / "notes [x].txt").write_text("mine")
    (lab.b / "notes [x].txt").write_text("theirs")
    dlg = _scan(row, wait_until)
    assert set(dlg.conflicts) == {"notes [x].txt", "notes/x.txt"}
    dlg._resolve(["notes [x].txt"], "local")
    _settled(dlg, wait_until)
    assert (lab.b / "notes [x].txt").read_text() == "mine"
    assert (lab.b / "notes/x.txt").read_text() == "theirs"
    assert row.engine.conflicts == {"notes/x.txt"}
    dlg.done(0)


def test_deleted_side_says_that_it_deletes(lab, row, wait_until):
    for root in (lab.a, lab.b):
        (root / "f").write_text("1")
        (root / "keep").write_text("1")
        os.utime(root / "f", (1e9, 1e9))
        os.utime(root / "keep", (1e9, 1e9))
    row.run_sync()
    wait_until(lambda: row.process is None)
    (lab.a / "f").write_text("edited")
    (lab.b / "f").unlink()
    dlg = _scan(row, wait_until)
    to_remote, to_local = dlg._widgets["f"]["buttons"]
    assert (to_remote.text(), to_local.text()) == ("Local → remote", "Delete locally")
    to_local.click()
    _settled(dlg, wait_until)
    assert not (lab.a / "f").exists()
    assert lab.kept("a") == {"f": "edited"}
    dlg.done(0)


def test_date_only_differences_are_settled_without_touching_real_conflicts(
        lab, row, wait_until):
    for name in ("same1", "same2"):
        (lab.a / name).write_text("same")
        (lab.b / name).write_text("same")
        os.utime(lab.a / name, (1e9, 1e9))
    for name in ("real", "real [1]*"):
        (lab.a / name).write_text("mine")
        (lab.b / name).write_text("theirs")
    dlg = _scan(row, wait_until)
    assert dlg.dates_btn.text() == "Settle 2 date-only differences"
    dlg.dates_btn.click()
    _settled(dlg, wait_until)
    assert set(dlg.conflicts) == {"real", "real [1]*"}
    assert dlg.dates_btn.isHidden()
    assert (lab.a / "same1").stat().st_mtime > 1.1e9  # the newer date won
    assert lab.tree(lab.a) == {
        "same1": "same", "same2": "same", "real": "mine", "real [1]*": "mine"}
    assert lab.tree(lab.b)["real"] == "theirs"
    dlg.done(0)


def test_bulk_resolution_needs_a_yes(lab, row, wait_until, monkeypatch):
    for name in ("f", "g"):
        (lab.a / name).write_text("mine")
        (lab.b / name).write_text("theirs")
    dlg = _scan(row, wait_until)
    monkeypatch.setattr(QMessageBox, "warning",
                        lambda *a, **k: QMessageBox.StandardButton.Cancel)
    dlg.all_local_btn.click()
    assert not dlg._busy()
    monkeypatch.setattr(QMessageBox, "warning",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)
    dlg.all_local_btn.click()
    _settled(dlg, wait_until)
    assert (lab.b / "f").read_text() == (lab.b / "g").read_text() == "mine"
    dlg.done(0)


def test_scan_that_cannot_start_does_not_hang(row, monkeypatch, tmp_path, wait_until):
    monkeypatch.setenv("PATH", str(tmp_path))
    dlg = cf.ConflictsDialog(row)
    wait_until(lambda: "failed" in dlg.info.text().lower())
    dlg.done(0)


def test_settling_dates_touches_nothing_else(lab, row, wait_until):
    for name in ("edited", "keep"):
        (lab.a / name).write_text(name)
    row.run_sync()
    wait_until(lambda: row.process is None)
    names = [" lead", "sp ", "a -> b"]  # unison trims and splits these in patterns
    for name in (*names, "same"):
        (lab.a / name).write_text("mine" if name in names else "same")
        (lab.b / name).write_text("theirs" if name in names else "same")
        os.utime(lab.a / name, (1e9, 1e9))
    lab.a.chmod(0o700)  # the pair's own folder differs too
    lab.b.chmod(0o750)
    (lab.a / "edited").write_text("a routine change")
    dlg = _scan(row, wait_until)
    dlg.dates_btn.click()
    _settled(dlg, wait_until)
    assert (lab.a / "same").stat().st_mtime > 1.1e9
    rest = {"edited": "a routine change", "keep": "keep", "same": "same"}
    assert lab.tree(lab.a) == {**dict.fromkeys(names, "mine"), **rest}
    assert lab.tree(lab.b) == {**dict.fromkeys(names, "theirs"), **rest, "edited": "edited"}
    dlg.done(0)
