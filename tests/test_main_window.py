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


def test_line_color_file_named_error_is_not_red():
    assert mw.MainWindow._line_color("error.log") != "#ff6b6b"


def test_line_color_path_with_failed_is_not_red():
    assert mw.MainWindow._line_color("[END] src/failed_test.py") != "#ff6b6b"


def test_line_color_fatal_error_is_red():
    assert mw.MainWindow._line_color("Fatal error: server died") == "#ff6b6b"


def test_line_color_skipped_deletion_is_warning():
    assert mw.MainWindow._line_color("skipped: foo (would delete a file)") == "#f0a24b"


def test_line_color_command_is_blue():
    assert mw.MainWindow._line_color("$ unison /a /b") == "#7ec8ff"


def test_line_color_success_is_green():
    assert mw.MainWindow._line_color("Synchronization complete (code 0)") == "#6fcf7f"


def test_main_window_has_minimum_size(window):
    assert window.minimumWidth() >= 640
    assert window.minimumHeight() >= 420


def test_log_filter_hides_nonmatching_lines(window):
    window.log("syncing apple.txt", raw=True)
    window.log("syncing banana.txt", raw=True)
    window.log_filter.setText("apple")
    shown = window.log_view.toPlainText()
    assert "apple.txt" in shown
    assert "banana.txt" not in shown
    # clearing the filter brings every buffered line back
    window.log_filter.setText("")
    shown = window.log_view.toPlainText()
    assert "apple.txt" in shown and "banana.txt" in shown


def test_log_filter_applies_to_new_lines(window):
    window.log_filter.setText("keep")
    window.log("keep this one", raw=True)
    window.log("drop that one", raw=True)
    shown = window.log_view.toPlainText()
    assert "keep this one" in shown
    assert "drop that one" not in shown


def test_clear_log_empties_buffer_and_view(window):
    window.log("something", raw=True)
    window._clear_log()
    assert window.log_view.toPlainText() == ""
    assert len(window._log_entries) == 0
