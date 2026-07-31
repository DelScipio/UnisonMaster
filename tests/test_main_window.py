"""Main window: empty-state panel visibility."""

import pytest

import unisonmaster.main_window as mw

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
