"""Log panel: buffering, rendering and the three filters."""

import time

import pytest

from unisonmaster.log_model import LogEvent
from unisonmaster.log_panel import _COMMAND_COLOR, _LEVEL_COLORS, MAX_EVENTS, LogPanel


@pytest.fixture
def panel(qapp):
    p = LogPanel()
    yield p
    p.deleteLater()


def add(panel, pair, level, message):
    panel.append(LogEvent(when=time.time(), pair=pair, level=level, message=message))


def test_appended_event_is_rendered(panel):
    add(panel, "Docs", "ok", "✓ Synced")
    assert "✓ Synced" in panel.view.toPlainText()


def test_pair_name_is_written_on_the_line(panel):
    add(panel, "Docs", "ok", "✓ Synced")
    assert "Docs" in panel.view.toPlainText()


def test_pairless_event_renders_without_a_tag(panel):
    panel.log("Settings saved")
    assert "Settings saved" in panel.view.toPlainText()


# ---------- substring filter ----------


def test_substring_filter_hides_nonmatching(panel):
    add(panel, "Docs", "ok", "syncing apple.txt")
    add(panel, "Docs", "ok", "syncing banana.txt")
    panel.filter_edit.setText("apple")
    shown = panel.view.toPlainText()
    assert "apple.txt" in shown
    assert "banana.txt" not in shown


def test_clearing_the_filter_restores_buffered_lines(panel):
    add(panel, "Docs", "ok", "syncing apple.txt")
    add(panel, "Docs", "ok", "syncing banana.txt")
    panel.filter_edit.setText("apple")
    panel.filter_edit.setText("")
    shown = panel.view.toPlainText()
    assert "apple.txt" in shown and "banana.txt" in shown


def test_filter_applies_to_new_lines(panel):
    panel.filter_edit.setText("keep")
    add(panel, "Docs", "ok", "keep this one")
    add(panel, "Docs", "ok", "drop that one")
    shown = panel.view.toPlainText()
    assert "keep this one" in shown
    assert "drop that one" not in shown


def test_filter_matches_the_pair_name_too(panel):
    add(panel, "Gamma", "ok", "something")
    add(panel, "Docs", "ok", "something")
    panel.filter_edit.setText("gamma")
    assert panel.view.toPlainText().count("something") == 1


# ---------- pair filter ----------


def test_pair_filter_narrows_to_one_pair(panel):
    panel.set_pairs(["Gamma", "Docs"])
    add(panel, "Gamma", "ok", "alpha line")
    add(panel, "Docs", "ok", "beta line")
    panel.pair_combo.setCurrentText("Docs")
    shown = panel.view.toPlainText()
    assert "beta line" in shown
    assert "alpha line" not in shown


def test_pair_filter_all_shows_everything(panel):
    panel.set_pairs(["Gamma", "Docs"])
    add(panel, "Gamma", "ok", "alpha line")
    add(panel, "Docs", "ok", "beta line")
    panel.pair_combo.setCurrentIndex(0)
    shown = panel.view.toPlainText()
    assert "alpha line" in shown and "beta line" in shown


def test_set_pairs_keeps_the_current_selection(panel):
    panel.set_pairs(["Gamma", "Docs"])
    panel.pair_combo.setCurrentText("Docs")
    panel.set_pairs(["Gamma", "Docs", "Photos"])
    assert panel.pair_combo.currentText() == "Docs"


def test_set_pairs_falls_back_to_all_when_pair_disappears(panel):
    panel.set_pairs(["Gamma", "Docs"])
    panel.pair_combo.setCurrentText("Docs")
    panel.set_pairs(["Gamma"])
    assert panel.pair_combo.currentIndex() == 0


# ---------- level filter ----------


def test_level_filter_warnings_and_errors(panel):
    add(panel, "Docs", "ok", "an ok line")
    add(panel, "Docs", "warn", "a warn line")
    add(panel, "Docs", "error", "an error line")
    panel.level_combo.setCurrentIndex(1)  # warnings and errors
    shown = panel.view.toPlainText()
    assert "a warn line" in shown and "an error line" in shown
    assert "an ok line" not in shown


def test_level_filter_errors_only(panel):
    add(panel, "Docs", "ok", "an ok line")
    add(panel, "Docs", "warn", "a warn line")
    add(panel, "Docs", "error", "an error line")
    panel.level_combo.setCurrentIndex(2)  # errors only
    shown = panel.view.toPlainText()
    assert "an error line" in shown
    assert "a warn line" not in shown and "an ok line" not in shown


def test_info_and_ok_are_both_kept_by_the_all_level(panel):
    add(panel, "Docs", "info", "an info line")
    add(panel, "Docs", "ok", "an ok line")
    shown = panel.view.toPlainText()
    assert "an info line" in shown and "an ok line" in shown


# ---------- combinations ----------


def test_filters_combine(panel):
    panel.set_pairs(["Gamma", "Docs"])
    add(panel, "Gamma", "error", "gamma boom")
    add(panel, "Docs", "error", "docs boom")
    add(panel, "Docs", "ok", "docs fine")
    panel.pair_combo.setCurrentText("Docs")
    panel.level_combo.setCurrentIndex(2)
    shown = panel.view.toPlainText()
    assert "docs boom" in shown
    assert "gamma boom" not in shown and "docs fine" not in shown


# ---------- buffer ----------


def test_clear_empties_buffer_and_view(panel):
    add(panel, "Docs", "ok", "something")
    panel.clear()
    assert panel.view.toPlainText() == ""
    assert len(panel._events) == 0


def test_buffer_is_capped(panel):
    for i in range(MAX_EVENTS + 50):
        add(panel, "Docs", "ok", f"line {i}")
    assert len(panel._events) == MAX_EVENTS
    assert "line 0" not in panel.view.toPlainText()
    assert "line 5049" in panel.view.toPlainText()


# ---------- HTML escaping ----------

# _render() runs event.pair and event.message through html.escape() before
# handing the string to QPlainTextEdit.appendHtml(). Every test above reads
# back via toPlainText(), which round-trips through Qt's rich-text parser:
# escaped input comes back as the original literal characters, while
# unescaped input would be interpreted as markup (tags consumed, entities
# resolved) and would come back altered or missing. That makes toPlainText()
# a genuine oracle here, not just a convenience: if escape() were dropped,
# these assertions would fail rather than silently pass.


def test_message_with_angle_brackets_and_ampersand_survives(panel):
    add(panel, "Docs", "ok", "syncing a<b>&c.txt")
    assert "syncing a<b>&c.txt" in panel.view.toPlainText()


def test_tag_like_message_is_displayed_literally(panel):
    add(panel, "Docs", "ok", "<b>bold</b>")
    assert "<b>bold</b>" in panel.view.toPlainText()


def test_script_like_message_is_displayed_literally(panel):
    add(panel, "Docs", "ok", "<script>alert(1)</script>")
    assert "<script>alert(1)</script>" in panel.view.toPlainText()


def test_pair_name_with_special_chars_survives(panel):
    add(panel, "A&B<C>", "ok", "something")
    assert "A&B<C>" in panel.view.toPlainText()


def test_pair_colour_is_stable_across_instances(panel, qapp):
    other = LogPanel()
    assert panel._pair_color("Gamma") == other._pair_color("Gamma")
    other.deleteLater()


def test_different_pairs_usually_get_different_colours(panel):
    colors = {panel._pair_color(n) for n in ("Gamma", "Docs", "Photos")}
    assert len(colors) >= 2


# ---------- colour mapping ----------

# Asserted against _render()'s returned markup directly rather than
# view.toHtml(): _render() is the unit that actually decides colours, and
# toHtml() round-trips the string through Qt's rich-text engine, which is
# free to reformat colours or rewrite the span/style scaffolding. Reading
# _render()'s return value keeps these tests pinned to the code this module
# owns instead of to Qt's serialisation quirks.


def _render_for(panel, pair, level, message):
    event = LogEvent(when=time.time(), pair=pair, level=level, message=message)
    return panel._render(event)


def test_level_colours_are_all_distinct():
    assert len(set(_LEVEL_COLORS.values())) == len(_LEVEL_COLORS)


@pytest.mark.parametrize("level", ["info", "ok", "warn", "error"])
def test_each_level_renders_its_own_colour(panel, level):
    html = _render_for(panel, "Docs", level, "a plain message")
    assert f'color:{_LEVEL_COLORS[level]};' in html


def test_command_message_overrides_level_colour(panel):
    # pick a level whose colour differs from the command colour, so the
    # override is actually exercised rather than accidentally matching
    level = "error"
    assert _LEVEL_COLORS[level] != _COMMAND_COLOR
    html = _render_for(panel, "Docs", level, "$ unison Docs")
    assert f'color:{_COMMAND_COLOR};' in html
    assert f'color:{_LEVEL_COLORS[level]};' not in html


def test_pair_name_renders_in_pair_colour_not_level_colour(panel):
    level = "error"
    pair_color = panel._pair_color("Docs")
    assert pair_color != _LEVEL_COLORS[level]
    html = _render_for(panel, "Docs", level, "boom")
    assert f'<span style="color:{pair_color};">Docs</span>' in html
