"""Choosing and signing in to a cloud account in the pair form."""

import pytest
from PySide6.QtWidgets import QMessageBox

import unisonmaster.dialogs as d
import unisonmaster.rclone_cmd as rc
from test_profile_row import PROFILE, StubMain
from unisonmaster.profile_row import ProfileRow

# asks one question, prints the link, stores a token and ends, as rclone does
FAKE = """#!/bin/sh
conf=
for a in "$@"; do [ "$prev" = --config ] && conf=$a; prev=$a; done
case "$*" in
  *--continue*)
    echo 'go to the following link: http://127.0.0.1:53682/auth?state=abc' >&2
    [ -n "$FAKE_HANG" ] && exec sleep 30
    echo 'token = {}' >> "$conf"
    echo '{"State": "", "Option": null, "Error": ""}';;
  *) echo '{"State": "s", "Option": {"Name": "config_is_local", "DefaultStr": "true"}, "Error": ""}';;
esac
"""


@pytest.fixture
def fake_rclone(tmp_path, monkeypatch):
    path = tmp_path / "rclone"
    path.write_text(FAKE)
    path.chmod(0o755)
    monkeypatch.setattr(rc, "find_rclone", lambda: str(path))


def _choose(dlg, text):
    dlg.where_combo.setCurrentIndex(dlg.where_combo.findText(text))


def test_a_server_stays_the_default(qapp):
    dlg = d.ProfileDialog(None)
    assert dlg.host_edit.isVisibleTo(dlg) and not dlg.signin_btn.isVisibleTo(dlg)
    assert "cloud" not in dlg.profile()


def test_signing_in_adds_and_selects_the_account(qapp, fake_rclone, wait_until, tmp_path):
    dlg = d.ProfileDialog(None)
    _choose(dlg, "Connect Google Drive…")
    assert not dlg.host_edit.isVisibleTo(dlg) and dlg.client_id_edit.isVisibleTo(dlg)
    dlg.local_edit.setText(str(tmp_path))
    dlg.remote_edit.setText("/Docs/")
    assert dlg.profile()["cloud"] == ""
    dlg.signin_btn.click()
    wait_until(lambda: dlg.where_combo.currentText() == "Google Drive")
    profile = dlg.profile()
    assert (profile["cloud"], profile["remote"]) == ("Google Drive", "Docs")
    assert "host" not in profile


def test_closing_the_form_gives_up_the_sign_in(qapp, fake_rclone, wait_until, monkeypatch):
    monkeypatch.setenv("FAKE_HANG", "1")
    dlg = d.ProfileDialog(None)
    _choose(dlg, "Connect OneDrive…")
    assert not dlg.client_id_edit.isVisibleTo(dlg)
    dlg.signin_btn.click()
    wait_until(lambda: "127.0.0.1:53682" in dlg.test_label.text())
    assert dlg.signin_btn.text() == "Cancel"
    dlg.signin_btn.click()
    wait_until(lambda: dlg.signin_btn.text() == "Sign in")
    assert rc.accounts() == {}
    dlg.signin_btn.click()
    dlg.reject()
    assert dlg._signin is None


def test_an_edited_cloud_pair_round_trips(qapp, cloud_lab):
    dlg = d.ProfileDialog(None, cloud_lab.profile)
    assert dlg.where_combo.currentText() == "Google Drive"
    profile = dlg.profile()
    assert all(profile[k] == cloud_lab.profile[k] for k in ("local", "cloud", "remote"))


def test_an_account_that_is_gone_is_still_shown(qapp, tmp_path):
    dlg = d.ProfileDialog(None, {"name": "x", "local": str(tmp_path), "cloud": "Old",
                                 "remote": "Docs"})
    assert dlg.profile()["cloud"] == "Old"


def test_connection_test_tells_whether_the_folder_exists(qapp, cloud_lab, wait_until):
    dlg = d.ProfileDialog(None, cloud_lab.profile)
    dlg.test_btn.click()
    wait_until(lambda: dlg.test_btn.isEnabled())
    assert "will be created" in dlg.test_label.text()
    cloud_lab.b.mkdir()
    dlg.test_btn.click()
    wait_until(lambda: dlg.test_btn.isEnabled())
    assert "The folder exists" in dlg.test_label.text()


def test_switching_a_pair_to_the_cloud_drops_the_server(qapp, cloud_lab, monkeypatch):
    row = ProfileRow(StubMain(), {**PROFILE, "password": "secret", "local": str(cloud_lab.a)})

    def choose(dlg):
        _choose(dlg, "Google Drive")
        return True

    monkeypatch.setattr(d.ProfileDialog, "exec", choose)
    row.edit_profile()
    assert row.profile["cloud"] == "Google Drive" and not {"host", "password"} & set(row.profile)
    assert row.engine.poll_secs == 300  # the engine changed with it
    monkeypatch.setattr(d.ProfileDialog, "exec", lambda dlg: (
        dlg.where_combo.setCurrentIndex(0), dlg.host_edit.setText("h"), True)[-1])
    row.edit_profile()
    assert "cloud" not in row.profile and row.profile["host"] == "h"


def test_held_deletions_offer_apply_or_bring_back(qapp, cloud_lab, monkeypatch):
    row = ProfileRow(StubMain(), cloud_lab.profile)
    row.engine._pending_deletions = {("f", "local")}
    started = []
    monkeypatch.setattr(row.engine, "_start_unison",
                        lambda watch: started.append(row.engine._step))
    for role, step in ((QMessageBox.ButtonRole.DestructiveRole, ""),
                       (QMessageBox.ButtonRole.AcceptRole, "back"),
                       (QMessageBox.ButtonRole.RejectRole, None)):
        started.clear()
        monkeypatch.setattr(QMessageBox, "exec", lambda _box: 0)
        monkeypatch.setattr(QMessageBox, "clickedButton", lambda box, role=role: next(
            b for b in box.buttons() if box.buttonRole(b) == role))
        row._open_deletions_dialog()
        assert started == ([] if step is None else [step])
        assert row.engine._approved == ({("f", "local")} if step == "" else set())
        row.engine._approved = set()
        row.engine._step = ""
