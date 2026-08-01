"""Settings dialog: layout split, unchanged stored keys."""

import pytest

from unisonmaster.config import DEFAULT_SETTINGS
from unisonmaster.dialogs import SettingsDialog


@pytest.fixture
def dialog(qapp):
    dlg = SettingsDialog(None, dict(DEFAULT_SETTINGS))
    yield dlg
    dlg.deleteLater()


def test_round_trips_every_stored_key(dialog):
    assert set(dialog.settings()) == set(DEFAULT_SETTINGS)


def test_defaults_survive_a_round_trip(dialog):
    assert dialog.settings() == DEFAULT_SETTINGS


def test_custom_values_survive_a_round_trip(qapp):
    stored = {**DEFAULT_SETTINGS, "max_threads": 40, "deletion_guard": False,
              "large_file_resume": True, "large_file_threshold_mb": 250}
    dlg = SettingsDialog(None, stored)
    assert dlg.settings() == stored
    dlg.deleteLater()


def test_advanced_section_exists_and_starts_collapsed(dialog):
    assert dialog.advanced_box is not None
    assert dialog.advanced_box.isCheckable()
    assert not dialog.advanced_box.isChecked()


def test_advanced_holds_ciphers_and_resume(dialog):
    assert dialog.ciphers_box.parent() is dialog.advanced_box
    assert dialog.resume_box.parent() is dialog.advanced_box


def test_primary_controls_are_not_in_advanced(dialog):
    for widget in (dialog.deletion_guard_box, dialog.compression_box,
                   dialog.threads_spin):
        assert widget.parent() is not dialog.advanced_box


def test_threshold_follows_the_resume_checkbox(dialog):
    # a checkable QGroupBox disables its children while unchecked, so open
    # the section before asserting on the child's own enabled state
    dialog.advanced_box.setChecked(True)
    dialog.resume_box.setChecked(False)
    assert not dialog.threshold_spin.isEnabled()
    dialog.resume_box.setChecked(True)
    assert dialog.threshold_spin.isEnabled()


def test_collapsed_advanced_still_reports_its_values(qapp):
    """Collapsing must not silently rewrite settings: a disabled child keeps
    its value, so OK on an untouched dialog is a no-op."""
    stored = {**DEFAULT_SETTINGS, "large_file_threshold_mb": 250}
    dlg = SettingsDialog(None, stored)
    # A non-default value inside Advanced auto-opens the section, so
    # collapse it explicitly here — that's the case this test is about.
    dlg.advanced_box.setChecked(False)
    assert not dlg.advanced_box.isChecked()
    assert dlg.settings() == stored
    dlg.deleteLater()


def test_advanced_opens_when_a_non_default_value_is_stored(qapp):
    dlg = SettingsDialog(None, {**DEFAULT_SETTINGS, "large_file_resume": True})
    assert dlg.advanced_box.isChecked()
    dlg.deleteLater()


def test_advanced_opens_for_a_non_default_threshold(qapp):
    """threshold_spin also lives inside Advanced; a non-default value there
    must auto-open the section just like ciphers_box/resume_box do."""
    dlg = SettingsDialog(None, {**DEFAULT_SETTINGS, "large_file_threshold_mb": 250})
    assert dlg.advanced_box.isChecked()
    dlg.deleteLater()


def test_deletion_guard_defaults_on_when_missing(qapp):
    """An empty settings dict (first run, or a pre-upgrade settings.json
    missing a key) must fall back to exactly DEFAULT_SETTINGS — pinning all
    six inline settings.get(key, <default>) fallbacks in dialogs.py against
    config.DEFAULT_SETTINGS."""
    dlg = SettingsDialog(settings={})
    assert dlg.settings() == DEFAULT_SETTINGS
    dlg.deleteLater()
