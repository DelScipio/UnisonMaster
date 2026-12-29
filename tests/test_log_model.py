"""Translation of raw unison output into log events."""

import pytest

from unisonmaster.log_model import LEVEL_RANK, LogEvent, classify, command_summary, short_path


# ---------- dropped chrome ----------


@pytest.mark.parametrize("line", [
    "",
    "   ",
    "[BGN] copying headANT/1909.jpg",
    "local          remote",
])
def test_chrome_lines_are_dropped(line):
    assert classify(line) is None


# ---------- per-file actions ----------


def test_copying_becomes_copied():
    assert classify("[END] copying headANT/1909.jpg") == ("ok", "↑ Copied headANT/1909.jpg")


def test_updating_becomes_updated():
    assert classify("[END] updating notes.md") == ("ok", "↓ Updated notes.md")


def test_deleting_becomes_deleted_and_warns():
    assert classify("[END] deleting oldset/stale.txt") == (
        "warn", "✕ Deleted oldset/stale.txt")


def test_unknown_end_verb_keeps_the_remainder():
    assert classify("[END] frobnicating x") == ("ok", "frobnicating x")


# ---------- results ----------


def test_nothing_to_do_is_plain_english():
    assert classify("Nothing to do: replicas have not changed since last sync.") == (
        "ok", "✓ Already up to date")


def test_sync_complete_reports_items_and_elapsed():
    line = "Synchronization complete at 14:32:15  (12 items transferred, 0 skipped, 0 failed)"
    assert classify(line, elapsed=8.23) == ("ok", "✓ Synced — 12 items in 8.2 s")


def test_sync_complete_singular_item():
    line = "Synchronization complete at 14:32:15  (1 item transferred, 0 skipped, 0 failed)"
    assert classify(line, elapsed=1.0) == ("ok", "✓ Synced — 1 item in 1.0 s")


def test_sync_complete_without_elapsed_omits_duration():
    line = "Synchronization complete at 14:32:15  (12 items transferred, 0 skipped, 0 failed)"
    assert classify(line) == ("ok", "✓ Synced — 12 items")


def test_sync_complete_unparseable_counts_still_succeeds():
    level, message = classify("Synchronization complete")
    assert level == "ok"
    assert message.startswith("✓ Synced")


# ---------- deletion guard ----------


def test_skipped_deletion_is_translated():
    line = "skipped: oldset/stale.txt (would delete a file with nodeletion set)"
    assert classify(line) == ("warn", "⚠ Held back deletion of oldset/stale.txt")


def test_skipped_conflict_points_at_conflicts_dialog():
    line = "  skipped: f.txt (contents changed on both sides)"
    level, message = classify(line)
    assert level == "warn"
    assert "f.txt" in message and "Conflicts" in message


def test_sync_complete_with_skips_warns_instead_of_green_check():
    line = "Synchronization complete at 10:25:07  (0 items transferred, 1 skipped, 0 failed)"
    assert classify(line) == ("warn", "⚠ Partial sync — 0 items, 1 skipped")
    assert classify(line, elapsed=2.0) == ("warn", "⚠ Partial sync — 0 items, 1 skipped in 2.0 s")


# ---------- connection ----------


def test_connected_names_the_host():
    line = "Connected [//johnwick//srv/gamma -> //localhost//home/x/gamma]"
    assert classify(line) == ("info", "Connected to johnwick")


# ---------- errors ----------


@pytest.mark.parametrize("line", [
    "Fatal error: Lost connection with the server",
    "Host key verification failed.",
    "@@@@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @@@@",
    "ssh: connect to host johnwick port 2222: No route to host",
    "ssh: connect to host johnwick port 2222: Connection refused",
    "Permission denied (publickey,password).",
])
def test_failure_phrases_are_errors(line):
    level, _ = classify(line)
    assert level == "error"


# ---------- the miscolouring bug this replaces ----------


def test_filename_containing_error_is_not_an_error():
    level, _ = classify("[END] copying logs/error.log")
    assert level == "ok"


def test_filename_containing_failed_is_not_an_error():
    level, _ = classify("[END] copying src/failed_test.py")
    assert level == "ok"


# ---------- passthrough ----------


def test_unrecognised_line_passes_through_verbatim():
    assert classify("some future unison message") == ("info", "some future unison message")


def test_command_summary_line_is_info():
    assert classify("$ unison ~/a ⇄ host /b") == ("info", "$ unison ~/a ⇄ host /b")


@pytest.mark.parametrize("line", [
    "\x00\x01binary junk",
    "x" * 10_000,
    "%s %d {} [](",
    "skipped:",
    "[END]",
    "Connected [",
])
def test_classify_never_raises(line):
    classify(line)  # must not raise, whatever it returns


# ---------- record ----------


def test_level_rank_orders_severity():
    assert LEVEL_RANK["info"] == LEVEL_RANK["ok"] < LEVEL_RANK["warn"] < LEVEL_RANK["error"]


def test_log_event_is_frozen():
    event = LogEvent(when=1.0, pair="Docs", level="ok", message="✓ Synced")
    with pytest.raises(Exception):
        event.message = "changed"


# ---------- short_path ----------


def test_short_path_exact_home_becomes_tilde(monkeypatch):
    monkeypatch.setenv("HOME", "/home/x")
    assert short_path("/home/x") == "~"


def test_short_path_sibling_sharing_prefix_is_left_alone(monkeypatch):
    monkeypatch.setenv("HOME", "/home/x")
    assert short_path("/home/xyz/f") == "/home/xyz/f"


# ---------- command summary ----------

SUMMARY_PROFILE = {
    "name": "Gamma",
    "local": "/home/x/proj/gamma",
    "user": "dev",
    "host": "johnwick",
    "port": 2222,
    "remote": "/srv/gamma",
    "ignores": [],
}


def test_summary_shortens_both_roots(monkeypatch):
    monkeypatch.setenv("HOME", "/home/x")
    assert command_summary(SUMMARY_PROFILE) == "$ unison ~/proj/gamma ⇄ johnwick /srv/gamma"


def test_summary_keeps_paths_outside_home_absolute(monkeypatch):
    monkeypatch.setenv("HOME", "/home/x")
    profile = {**SUMMARY_PROFILE, "local": "/mnt/data/gamma"}
    assert "/mnt/data/gamma" in command_summary(profile)
    assert "~" not in command_summary(profile)


def test_summary_counts_ignores(monkeypatch):
    monkeypatch.setenv("HOME", "/home/x")
    profile = {**SUMMARY_PROFILE, "ignores": ["Name .git", "Name node_modules"]}
    assert command_summary(profile).endswith("· 2 ignores")


def test_summary_singular_ignore(monkeypatch):
    monkeypatch.setenv("HOME", "/home/x")
    profile = {**SUMMARY_PROFILE, "ignores": ["Name .git"]}
    assert command_summary(profile).endswith("· 1 ignore")


def test_summary_ignores_override_replaces_profile_count(monkeypatch):
    monkeypatch.setenv("HOME", "/home/x")
    profile = {**SUMMARY_PROFILE, "ignores": ["Name .git", "Name node_modules"]}
    assert command_summary(profile, ignores=5).endswith("· 5 ignores")


def test_summary_ignores_override_zero_suppresses_segment(monkeypatch):
    monkeypatch.setenv("HOME", "/home/x")
    profile = {**SUMMARY_PROFILE, "ignores": ["Name .git", "Name node_modules"]}
    assert "ignore" not in command_summary(profile, ignores=0)


def test_summary_notes_watch_and_guard(monkeypatch):
    monkeypatch.setenv("HOME", "/home/x")
    out = command_summary(SUMMARY_PROFILE, watch=True, guard=True)
    assert "· watch" in out
    assert "· deletion guard on" in out


def test_summary_omits_guard_when_off(monkeypatch):
    monkeypatch.setenv("HOME", "/home/x")
    assert "deletion guard" not in command_summary(SUMMARY_PROFILE, guard=False)


def test_summary_is_one_line_and_short(monkeypatch):
    monkeypatch.setenv("HOME", "/home/x")
    profile = {**SUMMARY_PROFILE, "ignores": ["Name .git"] * 30}
    out = command_summary(profile, watch=True, guard=True)
    assert "\n" not in out
    assert len(out) < 120
