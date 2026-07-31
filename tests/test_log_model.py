"""Translation of raw unison output into log events."""

import pytest

from unisonmaster.log_model import LEVEL_RANK, LogEvent, classify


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
