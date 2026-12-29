"""Pair and ignore dialogs: validation, warnings, presets, connection test."""

import pytest
from PySide6.QtWidgets import QMessageBox

import unisonmaster.dialogs as d
from unisonmaster.pair_check import CODE_PRESET, GIT_WORKTREES


@pytest.fixture
def asked(monkeypatch):
    """Texts of the warning boxes shown; .answer is what they return."""
    class Asked(list):
        answer = QMessageBox.StandardButton.Cancel

    texts = Asked()

    def warning(_parent, _title, text, *_a, **_k):
        texts.append(text)
        return texts.answer

    monkeypatch.setattr(QMessageBox, "warning", warning)
    return texts


@pytest.fixture
def pair(tmp_path):
    (tmp_path / "docs").mkdir()
    return {"name": "Docs", "local": str(tmp_path / "docs"), "host": "example",
            "user": "dev", "port": 22, "remote": "/srv/docs", "ignores": ["Name x"]}


def _dialog(profile=None, **fields):
    dlg = d.ProfileDialog(None, profile)
    for name, value in fields.items():
        getattr(dlg, f"{name}_edit").setText(value)
    return dlg


def _accepted(dlg):
    dlg._validate()
    return dlg.result() == d.QDialog.DialogCode.Accepted


def test_old_pair_round_trips_as_two_way(qapp, asked, pair):
    dlg = _dialog(pair)
    assert _accepted(dlg) and asked == []
    profile = dlg.profile()
    assert profile["direction"] == "both" and profile["autostart"] is False
    assert all(profile[k] == v for k, v in pair.items() if k != "ignores")


def test_new_pair_gets_the_visible_preset_unless_unticked(qapp, pair):
    dlg = _dialog(local=pair["local"], host="example", user="dev", remote="~/docs")
    assert not dlg.preset_box.isHidden() and dlg.preset_box.isChecked()
    assert dlg.profile()["ignores"] == CODE_PRESET
    assert dlg.profile()["remote"] == "docs"  # unison takes "~" literally
    dlg.preset_box.setChecked(False)
    assert dlg.profile()["ignores"] == []
    assert _dialog(pair).preset_box.isHidden()


def test_errors_keep_the_dialog_open(qapp, asked, pair):
    dlg = _dialog(pair, host="", remote="/")
    assert not _accepted(dlg)
    assert "Enter the SSH host" in asked[0]


def test_missing_folder_is_created_only_after_a_yes(qapp, asked, pair, tmp_path):
    new = tmp_path / "new/folder"
    dlg = _dialog(pair, local=str(new))
    assert not _accepted(dlg)
    assert "will be created" in asked[0] and not new.exists()
    asked.answer = QMessageBox.StandardButton.Save
    assert _accepted(dlg) and new.is_dir()


def test_vanished_folder_of_an_existing_pair_is_not_recreated(qapp, asked, pair, tmp_path):
    (tmp_path / "docs").rmdir()  # an unplugged drive
    assert _accepted(_dialog(pair))
    assert not (tmp_path / "docs").exists()


def test_switching_to_one_way_says_what_it_overwrites(qapp, asked, pair):
    dlg = _dialog(pair)
    dlg.direction_combo.setCurrentIndex(dlg.direction_combo.findData("to_remote"))
    assert not _accepted(dlg)
    assert "on the server are OVERWRITTEN" in asked[0]
    asked.answer = QMessageBox.StandardButton.Save
    assert _accepted(dlg) and dlg.profile()["direction"] == "to_remote"
    asked.clear()
    assert _accepted(_dialog({**pair, "direction": "to_remote"})) and asked == []


def test_unknown_direction_has_to_be_picked(qapp, asked, pair):
    dlg = _dialog({**pair, "direction": "mirror"})
    assert dlg.profile()["direction"] == "mirror"
    assert not _accepted(dlg) and "Pick a direction" in asked[0]


def test_two_way_help_follows_the_deletion_guard(qapp, pair, monkeypatch):
    assert "held back" in _dialog(pair).direction_help.text()
    settings = {**d.load_settings(), "deletion_guard": False}
    monkeypatch.setattr(d, "load_settings", lambda: settings)
    assert "DELETED on the other without asking" in _dialog(pair).direction_help.text()


def test_connection_test_end_to_end(qapp, lab, wait_until):
    dlg = _dialog(lab.profile)
    dlg.test_btn.click()
    assert not dlg.test_btn.isEnabled()
    wait_until(dlg.test_btn.isEnabled)
    text = dlg.test_label.text()
    assert "Logged in to example as dev" in text and "✕" not in text
    lab.fail_file.write_text("ssh: connect to host example port 22: No route to host\n")
    dlg.test_btn.click()
    wait_until(dlg.test_btn.isEnabled)
    assert "offline or out of reach" in dlg.test_label.text()
    dlg.test_btn.click()
    dlg.reject()  # closing mid-test must not crash
    assert dlg._test_proc is None or dlg._test_proc.state().value == 0


# ---------- ignores ----------


def test_bad_pattern_is_caught_before_it_stops_every_sync(qapp, asked):
    dlg = d.IgnoresDialog(None, ["Name ok"])
    dlg.editor.setPlainText("Name ok\n*.log")
    dlg._validate()
    assert "*.log" in asked[0] and dlg.result() != d.QDialog.DialogCode.Accepted
    dlg.editor.setPlainText("Name ok")
    dlg._validate()
    assert dlg.result() == d.QDialog.DialogCode.Accepted


def test_presets_add_without_repeating(qapp, tmp_path):
    (tmp_path / "p/.git").mkdir(parents=True)
    dlg = d.IgnoresDialog(None, ["Name mine", CODE_PRESET[0]], str(tmp_path))
    assert not dlg.git_btn.isHidden() and "1 Git repository: p" in dlg.git_label.text()
    dlg.code_btn.click()
    dlg.git_btn.click()
    dlg.code_btn.click()
    assert sorted(dlg.ignores()) == sorted(["Name mine", *CODE_PRESET, *GIT_WORKTREES])


def test_no_git_warning_without_repositories(qapp, tmp_path):
    assert d.IgnoresDialog(None, [], str(tmp_path)).git_btn.isHidden()
