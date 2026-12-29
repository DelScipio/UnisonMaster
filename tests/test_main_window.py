"""Main window: empty-state panel visibility."""

import pytest

import unisonmaster.main_window as mw
from unisonmaster.config import DEFAULT_SETTINGS

PROFILE = {
    "name": "Test",
    "local": "/tmp/does-not-matter",
    "user": "dev",
    "host": "example",
    "port": 22,
    "remote": "/ws/Test",
    "ignores": [],
}


@pytest.fixture
def window(qapp, monkeypatch):
    monkeypatch.setattr(mw, "load_profiles", lambda: [])
    monkeypatch.setattr(mw, "save_profiles", lambda profiles: None)
    win = mw.MainWindow()
    yield win
    win.deleteLater()


def test_empty_panel_visible_without_profiles(window):
    assert not window.empty_panel.isHidden()


def test_empty_panel_hides_when_a_pair_is_added(window):
    window.profiles.append(dict(PROFILE))
    window._add_row(window.profiles[0])
    assert window.empty_panel.isHidden()


def test_empty_panel_returns_when_last_pair_is_removed(window):
    window.profiles.append(dict(PROFILE))
    window._add_row(window.profiles[0])
    window.remove_row(window.rows[0])
    assert not window.empty_panel.isHidden()


def test_main_window_has_minimum_size(window):
    assert window.minimumWidth() >= 640
    assert window.minimumHeight() >= 420


def test_log_shim_routes_to_the_panel(window):
    window.log("hello from the shim")
    assert "hello from the shim" in window.log_panel.view.toPlainText()


def test_log_shim_splits_multiline_text(window):
    window.log("first line\nsecond line")
    shown = window.log_panel.view.toPlainText()
    assert "first line" in shown and "second line" in shown


def test_log_event_carries_pair_and_level(window):
    window.log_event("Docs", "error", "✕ boom")
    assert "Docs" in window.log_panel.view.toPlainText()
    assert window.log_panel._events[-1].level == "error"


def test_pair_dropdown_tracks_added_rows(window):
    window.profiles.append(dict(PROFILE))
    window._add_row(window.profiles[0])
    assert window.log_panel.pair_combo.findText("Test") >= 0


# ---------- log shim level forwarding (I1) ----------


def test_log_shim_defaults_to_info_level(window):
    window.log("plain message")
    assert window.log_panel._events[-1].level == "info"


def test_log_shim_forwards_error_level(window):
    window.log("boom", level="error")
    assert window.log_panel._events[-1].level == "error"
    # and it must survive the "Errors only" filter
    window.log_panel.level_combo.setCurrentIndex(2)
    assert "boom" in window.log_panel.view.toPlainText()


def test_log_shim_error_level_survives_warnings_and_errors_filter(window):
    window.log("boom", level="error")
    window.log_panel.level_combo.setCurrentIndex(1)  # warnings and errors
    assert "boom" in window.log_panel.view.toPlainText()


# ---------- pair dropdown refresh on rename (I2) ----------


def test_edit_profile_refreshes_the_log_pair_dropdown(window):
    window.profiles.append(dict(PROFILE))
    window._add_row(window.profiles[0])
    assert window.log_panel.pair_combo.findText("Test") >= 0

    class StubDialog:
        def exec(self):
            return True

        def profile(self):
            return {**PROFILE, "name": "Renamed"}

    import unisonmaster.profile_row as pr
    orig_profile_dialog = pr.ProfileDialog
    pr.ProfileDialog = lambda parent, profile: StubDialog()
    try:
        window.rows[0].edit_profile()
    finally:
        pr.ProfileDialog = orig_profile_dialog

    assert window.log_panel.pair_combo.findText("Renamed") >= 0
    assert window.log_panel.pair_combo.findText("Test") < 0


# ---------- configuration writes ----------


def test_failed_save_is_logged_not_raised(window, monkeypatch):
    def full(_profiles):
        raise OSError("disk full")
    monkeypatch.setattr(mw, "save_profiles", full)
    window.persist()  # called from the engine: raising would kill the watch
    assert "disk full" in window.log_panel.view.toPlainText()


def test_removing_a_duplicate_pair_removes_that_one(window):
    window.profiles += [dict(PROFILE), dict(PROFILE)]
    for profile in list(window.profiles):
        window._add_row(profile)
    keep = window.rows[0].profile
    window.remove_row(window.rows[1])
    assert len(window.profiles) == 1 and window.profiles[0] is keep


def test_saving_settings_keeps_keys_from_a_newer_version(window, monkeypatch):
    saved = []
    monkeypatch.setattr(mw, "load_settings", lambda: {**DEFAULT_SETTINGS, "future": 1})
    monkeypatch.setattr(mw, "save_settings", saved.append)
    monkeypatch.setattr(mw.SettingsDialog, "exec", lambda self: True)
    window.open_settings()
    assert saved == [{**DEFAULT_SETTINGS, "future": 1}]


# ---------- start, background, quit ----------


@pytest.fixture
def quits(monkeypatch):
    calls = []
    monkeypatch.setattr(mw.QApplication, "quit", lambda: calls.append(1))
    return calls


def _answer(monkeypatch, button):
    asked = []
    monkeypatch.setattr(mw.QMessageBox, "question",
                        lambda *a, **k: asked.append(a[2]) or button)
    return asked


def test_only_autostart_pairs_start(window, monkeypatch):
    for name, value in (("yes", True), ("no", False), ("old", None), ("odd", "false")):
        profile = {**PROFILE, "name": name, "autostart": value}
        window._add_row(profile)
    started = []
    monkeypatch.setattr(mw.ProfileRow, "start_watch",
                        lambda row: started.append(row.display_name()))
    window.start_autostart()
    assert started == ["yes"]


def test_closing_quits_by_default(window, quits, monkeypatch):
    window.show()
    asked = _answer(monkeypatch, mw.QMessageBox.StandardButton.Cancel)
    assert not window.close() and not quits and asked == ["Quit UnisonMaster?"]
    _answer(monkeypatch, mw.QMessageBox.StandardButton.Yes)
    assert window.close() and quits


@pytest.mark.parametrize("tray", [True, False])
def test_keep_running_hides_or_minimises(window, quits, monkeypatch, tray):
    settings = {**DEFAULT_SETTINGS, "keep_running": True}
    monkeypatch.setattr(mw, "load_settings", lambda: settings)
    monkeypatch.setattr(mw.QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: tray))
    asked = _answer(monkeypatch, mw.QMessageBox.StandardButton.Yes)
    window.show()
    window.close()
    assert not quits and not asked
    assert window.isVisible() != tray and window.isMinimized() != tray
    window.bring_to_front()
    assert window.isVisible() and not window.isMinimized()
    window.quit()  # Ctrl+Q and the tray menu still quit
    assert quits


def test_shutdown_ends_everything_and_nothing_restarts(
        lab, window, quits, wait_until, monkeypatch):
    window._add_row(lab.profile)
    row = window.rows[-1]
    row.start_watch()
    wait_until(lambda: row.current_state() == "watching")
    monkeypatch.setattr("unisonmaster.profile_row.ConflictsDialog.exec",
                        lambda dlg: (dlg.show(), window.shutdown()))
    row.manage_conflicts()  # quitting while the dialog scans, watch paused
    assert quits and row.process is None
    assert not row.engine._retry_timer.isActive()


def test_missing_unison_shows_a_banner(window, monkeypatch, tmp_path):
    assert window.no_unison_label.isHidden() == bool(mw.shutil.which("unison"))
    monkeypatch.setenv("PATH", str(tmp_path))
    window._check_unison()
    assert not window.no_unison_label.isHidden()
