"""SettingsDialog round-trips the deletion_guard toggle."""

from unisonmaster.dialogs import SettingsDialog


def test_deletion_guard_checkbox_roundtrip(qapp):
    dlg = SettingsDialog(settings={"deletion_guard": True})
    assert dlg.deletion_guard_box.isChecked()
    dlg.deletion_guard_box.setChecked(False)
    assert dlg.settings()["deletion_guard"] is False
    dlg.deleteLater()


def test_deletion_guard_defaults_on_when_missing(qapp):
    dlg = SettingsDialog(settings={})
    assert dlg.settings()["deletion_guard"] is True
    dlg.deleteLater()
