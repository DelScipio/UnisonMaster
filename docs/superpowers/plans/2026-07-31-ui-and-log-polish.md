# UI and Log Polish Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make UnisonMaster's cards compact and icon-driven, turn the log into a tagged and translated event stream, and move all sync-path argv construction into one tested function.

**Architecture:** A new pure module `log_model.py` (no Qt) translates raw unison output into `(level, message)` pairs and renders the one-line command summary. A new `log_panel.py` widget owns the event buffer and the pair/level/substring filters, removing all logging code from `main_window.py`. A new `icons.py` writes an SVG icon set to the config dir at startup, mirroring the existing `config.ensure_assets()` pattern. `ProfileRow` is re-laid-out around those icons while keeping every attribute name its 635-line test file depends on.

**Tech Stack:** Python 3.10+, PySide6 (Qt Widgets), pytest. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-07-31-ui-and-log-polish-design.md`

## Global Constraints

- **No new dependencies.** Icons are hand-written SVG strings written to disk, not an icon theme or package.
- **`log_model.py` must not import PySide6.** It is pure string→string logic. A Qt import in it is a task failure.
- **These `ProfileRow` attribute names are load-bearing** and must survive Task 8 verbatim: `status`, `state_label`, `watch_btn`, `pending_btn`, `activity_label`, `progress_bar`, `select_box`, `sync_btn`, `conflicts_btn`, `ignores_btn`, `engine`, `profile`, `main`.
- **The engine→view interface documented at the top of `sync_engine.py` does not change.** `display_name`, `_set_status`, `_set_activity`, `show_progress`, `hide_progress`, `current_state`, `is_watch_on`, `set_watch_on`, `set_sync_enabled`, `on_pending_changed`, `request_deletions_prompt`, `request_hostkey_fix`, `request_wipe_recovery`.
- **`profiles.json` and `settings.json` keep their exact current keys, defaults and semantics.** All six settings keys are still written.
- **No unison flags are added or removed.** Task 1 is a pure refactor and its test proves byte-identical argv.
- **Unrecognised unison output is never swallowed.** `classify()` falls back to passing the line through verbatim.
- **Run tests with:** `.venv/bin/python -m pytest`
- **Every task ends with a commit.** Co-author trailer: `Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>`

## Deviations from the spec

Two things in the spec cannot be built as written. Both are resolved here; do not "fix" them back.

1. **No clickable *review* link in the log.** The spec's log table shows a *review* link next to held deletions. The log view is a `QPlainTextEdit`, which cannot host clickable anchors; making it a `QTextBrowser` would also forfeit `setMaximumBlockCount` and require hand-rolled trimming. The card's existing `pending_btn` ("⚠ N deletions pending") already opens exactly that dialog and is visible at the same time. The log states the fact; the card carries the action.
2. **`classify()` takes an optional `elapsed` argument.** The spec writes `classify(line)`, but the `Synced — N items in T s` line needs the elapsed time, which only `SyncEngine` knows. The signature is `classify(line, *, elapsed=None)` — still pure, still a function of its arguments only.

---

### Task 1: One `build_argv()` for the sync path

**Files:**
- Modify: `src/unisonmaster/unison_cmd.py`
- Modify: `src/unisonmaster/sync_engine.py:99-107` (delete `_unison_args`), `:115` (call site)
- Test: `tests/test_unison_cmd.py`

**Interfaces:**
- Consumes: existing `roots()`, `common_args()`, `deletion_guard_args()`.
- Produces: `build_argv(profile: dict, *, watch: bool = False, poll_fallback: bool = False) -> list[str]`. Task 3 and Task 8 both call it.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_unison_cmd.py`:

```python
# ---------- build_argv ----------


def _expected(profile, watch=False, poll_fallback=False):
    """The composition build_argv replaces, spelled out longhand."""
    args = (uc.roots(profile)
            + ["-batch", "-auto", "-prefer", "newer"]
            + uc.deletion_guard_args(profile)
            + uc.common_args(profile))
    if watch:
        args += ["-repeat", "30" if poll_fallback else "watch"]
    return args


def test_build_argv_one_shot_matches_current_composition(settings):
    assert uc.build_argv(PROFILE) == _expected(PROFILE)


def test_build_argv_watch_uses_fsmonitor(settings):
    args = uc.build_argv(PROFILE, watch=True)
    assert args == _expected(PROFILE, watch=True)
    assert args[-2:] == ["-repeat", "watch"]


def test_build_argv_watch_poll_fallback_uses_interval(settings):
    args = uc.build_argv(PROFILE, watch=True, poll_fallback=True)
    assert args == _expected(PROFILE, watch=True, poll_fallback=True)
    assert args[-2:] == ["-repeat", "30"]


def test_build_argv_poll_fallback_ignored_without_watch(settings):
    assert "-repeat" not in uc.build_argv(PROFILE, poll_fallback=True)


def test_build_argv_without_deletion_guard_has_no_nodeletion(settings):
    settings["deletion_guard"] = False
    args = uc.build_argv(PROFILE)
    assert "-nodeletion" not in args
    assert args == _expected(PROFILE)


def test_build_argv_with_deletion_guard_covers_both_roots(settings):
    settings["deletion_guard"] = True
    args = uc.build_argv(PROFILE)
    positions = [i for i, a in enumerate(args) if a == "-nodeletion"]
    assert [args[i + 1] for i in positions] == uc.roots(PROFILE)


def test_build_argv_starts_with_the_two_roots(settings):
    assert uc.build_argv(PROFILE)[:2] == uc.roots(PROFILE)


def test_build_argv_carries_profile_ignores(settings):
    profile = {**PROFILE, "ignores": ["Name .git", "Name node_modules"]}
    args = uc.build_argv(profile)
    assert args.count("-ignore") == 2
    assert "Name .git" in args
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_unison_cmd.py -k build_argv -v`
Expected: 8 errors, `AttributeError: module 'unisonmaster.unison_cmd' has no attribute 'build_argv'`

- [ ] **Step 3: Add `build_argv` to `unison_cmd.py`**

Change the config import at the top of `src/unisonmaster/unison_cmd.py`:

```python
from .config import CONFIG_DIR, POLL_INTERVAL_SEC, load_settings
```

Then add this function directly after `deletion_guard_args`:

```python
def build_argv(
    profile: dict, *, watch: bool = False, poll_fallback: bool = False
) -> list[str]:
    """The complete argv for a sync or watch run of one pair.

    The single place the sync path's flags are decided. Conflict scans and
    deletion-guard reruns build their own differently shaped invocations from
    roots()/common_args() instead — they are not syncs and share no ordering
    with one, so folding them in here would mean one API shaped like none of
    its four callers.
    """
    args = (roots(profile)
            + ["-batch", "-auto", "-prefer", "newer"]
            + deletion_guard_args(profile)
            + common_args(profile))
    if watch:
        args += ["-repeat", "watch" if not poll_fallback else str(POLL_INTERVAL_SEC)]
    return args
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_unison_cmd.py -v`
Expected: PASS, all tests in the file

- [ ] **Step 5: Point `SyncEngine` at it**

In `src/unisonmaster/sync_engine.py`, replace the import block at lines 37-39:

```python
from .unison_cmd import (
    build_argv, cleanup_wrapper, prepare_unison_process,
)
```

Delete the entire `_unison_args` method (lines 99-107), and in `_start_unison` replace:

```python
        args = self._unison_args(watch) + extra
```

with:

```python
        args = build_argv(
            self.profile, watch=watch, poll_fallback=self._poll_fallback
        ) + extra
```

Also delete the now-unused `POLL_INTERVAL_SEC` import if nothing else in the file uses it — check first: `grep -n POLL_INTERVAL_SEC src/unisonmaster/sync_engine.py`. It is still used by the fsmonitor fallback log message, so **keep the import**.

- [ ] **Step 6: Migrate the two tests that call the deleted method**

`tests/test_profile_row.py` calls `row.engine._unison_args(...)` directly in two tests, which Step 5 just deleted. Replace both:

```python
def test_unison_args_include_nodeletion_on_both_roots(row, monkeypatch, tmp_path):
    _guard_settings(monkeypatch, tmp_path)
    args = build_argv(row.profile, watch=False)
    idx = [i for i, a in enumerate(args) if a == "-nodeletion"]
    assert [args[i + 1] for i in idx] == [
        "/tmp/does-not-matter", "ssh://dev@example:22//ws/Test"]


def test_unison_args_without_guard_when_disabled(row, monkeypatch, tmp_path):
    _guard_settings(monkeypatch, tmp_path, on=False)
    assert "-nodeletion" not in build_argv(row.profile, watch=False)
```

and add to that file's imports:

```python
from unisonmaster.unison_cmd import build_argv
```

`_guard_settings` monkeypatches `unison_cmd.load_settings`, which `deletion_guard_args` resolves through its own module namespace, so it still controls `build_argv`.

- [ ] **Step 7: Run the full suite**

Run: `.venv/bin/python -m pytest`
Expected: PASS, no regressions

- [ ] **Step 8: Commit**

```bash
git add src/unisonmaster/unison_cmd.py src/unisonmaster/sync_engine.py tests/test_unison_cmd.py tests/test_profile_row.py
git commit -m "refactor: one build_argv() for the sync/watch path

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 2: `log_model.classify()`

**Files:**
- Create: `src/unisonmaster/log_model.py`
- Modify: `src/unisonmaster/deletion_guard.py:21-23` (import `skipped_deletion_path` from the new home)
- Test: `tests/test_log_model.py`

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `Level = str` — one of `"info"`, `"ok"`, `"warn"`, `"error"`
  - `LEVEL_RANK: dict[str, int]` — `info`/`ok` → 0, `warn` → 1, `error` → 2. Task 4 filters with it.
  - `LogEvent` frozen dataclass with fields `when: float`, `pair: str`, `level: str`, `message: str`. Tasks 4, 5, 6 construct it.
  - `classify(line: str, *, elapsed: float | None = None) -> tuple[str, str] | None`
  - `skipped_deletion_path(line: str) -> str | None` — moved here from `deletion_guard`.

The message returned by `classify` already carries its leading glyph (`↑`, `↓`, `✓`, `⚠`, `✕`). The panel colours by level; it does not add a second icon.

- [ ] **Step 1: Write the failing test**

Create `tests/test_log_model.py`:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_log_model.py -v`
Expected: collection error, `ModuleNotFoundError: No module named 'unisonmaster.log_model'`

- [ ] **Step 3: Write `log_model.py`**

Create `src/unisonmaster/log_model.py`:

```python
"""Pure translation of unison's output into log events.

No Qt in this module on purpose: every decision here is a function of a
string, so it can be tested string-in/record-out without a widget fixture.

This replaces the keyword-token colouring that used to live in MainWindow,
which guessed a line's severity by matching bare words like "error" and so
painted a file named error.log red. Levels here come from recognising what
the line actually is.
"""

import re
from dataclasses import dataclass

Level = str  # "info" | "ok" | "warn" | "error"

# info and ok share a rank: the level filter offers All / Warnings and
# errors / Errors only, and "ok" is not more severe than "info"
LEVEL_RANK: dict[str, int] = {"info": 0, "ok": 0, "warn": 1, "error": 2}


@dataclass(frozen=True)
class LogEvent:
    """One rendered line. `pair` is "" for application-level messages."""

    when: float
    pair: str
    level: str
    message: str


# skipped: <path> (would delete a file with nodeletion or nodeletionpartial set)
_SKIPPED_DELETE_RE = re.compile(r"^\s*skipped: (.+) \(would delete .*\)\s*$")

# Connected [//johnwick//srv/gamma -> //localhost//home/x/gamma]
_CONNECTED_RE = re.compile(r"Connected \[//([^/]+)//")

# Synchronization complete at 14:32:15  (12 items transferred, 0 skipped, 0 failed)
_ITEMS_RE = re.compile(r"\((\d+) items? transferred")

# [END] <verb> <path>
_END_VERBS = {
    "copying": ("ok", "↑ Copied"),
    "updating": ("ok", "↓ Updated"),
    "deleting": ("warn", "✕ Deleted"),
}

# whole phrases, never bare tokens: a path may contain the word "failed",
# but it will not contain "Host key verification failed"
_ERROR_SNIPPETS = (
    "fatal error",
    "host key verification failed",
    "identification has changed",
    "no route to host",
    "connection refused",
    "connection closed by",
    "permission denied",
    "could not connect",
    "server died",
)

_WARN_SNIPPETS = (
    "warning:",
    "watch interrupted",
    "retrying in",
)


def skipped_deletion_path(line: str) -> str | None:
    """The path in a unison 'skipped: … (would delete …)' line, if any."""
    m = _SKIPPED_DELETE_RE.match(line)
    return m.group(1) if m else None


def classify(line: str, *, elapsed: float | None = None) -> tuple[str, str] | None:
    """Translate one raw unison line into (level, message).

    Returns None for chrome that carries no information — blank lines, the
    [BGN] half of each file action, and the reconcile column header.

    Anything unrecognised is returned verbatim at info level, so output from
    a future unison version degrades to today's behaviour rather than
    vanishing. Never raises.

    Progress lines, the scan spinner and the _NOISE_SNIPPETS list are
    intercepted by SyncEngine._handle_line before this is reached.
    """
    s = line.strip()
    if not s or s.startswith("[BGN]") or s.split() == ["local", "remote"]:
        return None

    if s.startswith("[END]"):
        rest = s[len("[END]"):].strip()
        verb, _, target = rest.partition(" ")
        known = _END_VERBS.get(verb)
        if known and target:
            level, word = known
            return (level, f"{word} {target}")
        return ("ok", rest)

    held = skipped_deletion_path(s)
    if held is not None:
        return ("warn", f"⚠ Held back deletion of {held}")

    if "Nothing to do" in s:
        return ("ok", "✓ Already up to date")

    if "Synchronization complete" in s:
        m = _ITEMS_RE.search(s)
        if m:
            count = int(m.group(1))
            summary = f"{count} item{'' if count == 1 else 's'}"
        else:
            summary = "done"
        if elapsed is not None:
            return ("ok", f"✓ Synced — {summary} in {elapsed:.1f} s")
        return ("ok", f"✓ Synced — {summary}")

    m = _CONNECTED_RE.search(s)
    if m:
        return ("info", f"Connected to {m.group(1)}")

    low = s.lower()
    if any(snippet in low for snippet in _ERROR_SNIPPETS):
        return ("error", f"✕ {s}" if not s.startswith("✕") else s)
    if any(snippet in low for snippet in _WARN_SNIPPETS):
        return ("warn", s)

    return ("info", s)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_log_model.py -v`
Expected: PASS, all tests

- [ ] **Step 5: Move `skipped_deletion_path` off `deletion_guard`**

`deletion_guard.py` must not keep a second copy of that regex. In `src/unisonmaster/deletion_guard.py`, delete these two definitions:

```python
_SKIPPED_DELETE_RE = re.compile(r"^\s*skipped: (.+) \(would delete .*\)\s*$")
```

and

```python
def skipped_deletion_path(line: str) -> str | None:
    m = _SKIPPED_DELETE_RE.match(line)
    return m.group(1) if m else None
```

Add to its imports (after the `from .unison_cmd import …` line):

```python
from .log_model import skipped_deletion_path  # re-exported: callers import it from here
```

`sync_engine.py` imports `skipped_deletion_path` from `.deletion_guard` and keeps working unchanged through this re-export.

- [ ] **Step 6: Verify the move broke nothing**

Run: `.venv/bin/python -m pytest`
Expected: PASS. `tests/test_deletion_guard.py` exercises `skipped_deletion_path` and must stay green.

Also confirm the purity constraint holds:

Run: `grep -c PySide6 src/unisonmaster/log_model.py`
Expected: `0`

- [ ] **Step 7: Commit**

```bash
git add src/unisonmaster/log_model.py src/unisonmaster/deletion_guard.py tests/test_log_model.py
git commit -m "feat: log_model.classify() translates unison output to levelled messages

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 3: `log_model.command_summary()`

**Files:**
- Modify: `src/unisonmaster/log_model.py`
- Test: `tests/test_log_model.py`

**Interfaces:**
- Consumes: `unison_cmd.roots` is *not* used — the summary is built from the profile dict directly to keep `log_model` Qt-free (`unison_cmd` imports PySide6).
- Produces: `command_summary(profile: dict, *, watch: bool = False, guard: bool = False, ignores: int | None = None) -> str`. Task 6 calls it.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_log_model.py`:

First extend that file's existing top-level import:

```python
from unisonmaster.log_model import LEVEL_RANK, LogEvent, classify, command_summary
```

Then append the tests:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_log_model.py -k summary -v`
Expected: `ImportError: cannot import name 'command_summary'`

- [ ] **Step 3: Implement it**

Add to the top imports of `src/unisonmaster/log_model.py`:

```python
import os
```

Append to `src/unisonmaster/log_model.py`:

```python
def short_path(path: str) -> str:
    """Render a path under $HOME as ~/…, leave anything else alone.

    Public because the card's path label shortens the same way — one rule,
    one place.
    """
    home = os.path.expanduser("~")
    if home and (path == home or path.startswith(home + "/")):
        return "~" + path[len(home):]
    return path


def command_summary(
    profile: dict,
    *,
    watch: bool = False,
    guard: bool = False,
    ignores: int | None = None,
) -> str:
    """The one-line stand-in for the ~600-character unison command line.

    The full argv is still reachable from the card's ⋯ menu; this is what
    goes in the log, where the real thing was unreadable.
    """
    count = len(profile.get("ignores", [])) if ignores is None else ignores
    out = (f"$ unison {short_path(profile['local'])} ⇄ "
           f"{profile['host']} {profile['remote']}")
    if watch:
        out += " · watch"
    if guard:
        out += " · deletion guard on"
    if count:
        out += f" · {count} ignore{'' if count == 1 else 's'}"
    return out
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_log_model.py -v`
Expected: PASS, all tests

- [ ] **Step 5: Commit**

```bash
git add src/unisonmaster/log_model.py tests/test_log_model.py
git commit -m "feat: one-line command summary for the log

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 4: The `LogPanel` widget

**Files:**
- Create: `src/unisonmaster/log_panel.py`
- Test: `tests/test_log_panel.py`

**Interfaces:**
- Consumes: `log_model.LogEvent`, `log_model.LEVEL_RANK`.
- Produces the API Task 5 wires up:
  - `LogPanel(parent=None)`
  - `.append(event: LogEvent) -> None`
  - `.log(message: str, *, pair: str = "", level: str = "info") -> None`
  - `.set_pairs(names: list[str]) -> None`
  - `.clear() -> None`
  - `.view: QPlainTextEdit`, `.filter_edit: QLineEdit`, `.pair_combo: QComboBox`, `.level_combo: QComboBox`
  - `MAX_EVENTS: int = 5000`

- [ ] **Step 1: Write the failing test**

Create `tests/test_log_panel.py`:

```python
"""Log panel: buffering, rendering and the three filters."""

import time

import pytest

from unisonmaster.log_model import LogEvent
from unisonmaster.log_panel import MAX_EVENTS, LogPanel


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


def test_pair_colour_is_stable_across_instances(panel, qapp):
    other = LogPanel()
    assert panel._pair_color("Gamma") == other._pair_color("Gamma")
    other.deleteLater()


def test_different_pairs_usually_get_different_colours(panel):
    colors = {panel._pair_color(n) for n in ("Gamma", "Docs", "Photos")}
    assert len(colors) >= 2
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_log_panel.py -v`
Expected: collection error, `ModuleNotFoundError: No module named 'unisonmaster.log_panel'`

- [ ] **Step 3: Write `log_panel.py`**

Create `src/unisonmaster/log_panel.py`:

```python
"""The log console: an event buffer plus pair / level / substring filters.

Split out of MainWindow, which had grown a log buffer, an HTML renderer, a
keyword-based colouriser and a filter. Levels and message text now arrive
already decided from log_model; this module only renders and filters.
"""

from collections import deque
from datetime import datetime
from html import escape

from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QVBoxLayout, QWidget,
)

from .log_model import LEVEL_RANK, LogEvent

MAX_EVENTS = 5000

ALL_PAIRS = "All pairs"

# (label, minimum rank kept)
_LEVELS = (("All levels", 0), ("Warnings and errors", 1), ("Errors only", 2))

_LEVEL_COLORS = {
    "info": "#c8d0da",
    "ok": "#6fcf7f",
    "warn": "#f0a24b",
    "error": "#ff6b6b",
}

_TIME_COLOR = "#5c6570"
_COMMAND_COLOR = "#7ec8ff"

# fixed palette indexed by a stable hash of the pair name, so a pair keeps
# its colour across sessions. Six is enough to tell apart a realistic number
# of simultaneously active pairs; a collision beyond that is harmless
# because the name itself is written on every line.
_PAIR_COLORS = ("#7ec8ff", "#c58af9", "#5fd3bc", "#f5a97f", "#a6da95", "#eed49f")


class LogPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._events: deque[LogEvent] = deque(maxlen=MAX_EVENTS)

        title = QLabel("Log")
        title.setObjectName("subtle")

        self.pair_combo = QComboBox()
        self.pair_combo.addItem(ALL_PAIRS)
        self.pair_combo.currentIndexChanged.connect(self._rebuild)

        self.level_combo = QComboBox()
        for label, _rank in _LEVELS:
            self.level_combo.addItem(label)
        self.level_combo.currentIndexChanged.connect(self._rebuild)

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter…")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setMaximumWidth(220)
        self.filter_edit.textChanged.connect(self._rebuild)

        clear_btn = QPushButton("Clear")
        clear_btn.setObjectName("chip")
        clear_btn.clicked.connect(self.clear)

        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setMaximumBlockCount(MAX_EVENTS)

        header = QHBoxLayout()
        header.setContentsMargins(4, 0, 4, 0)
        header.addWidget(title)
        header.addStretch()
        header.addWidget(self.pair_combo)
        header.addWidget(self.level_combo)
        header.addWidget(self.filter_edit)
        header.addWidget(clear_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(4)
        layout.addLayout(header)
        layout.addWidget(self.view)

    # ---------- input ----------

    def append(self, event: LogEvent) -> None:
        self._events.append(event)
        if self._matches(event):
            self.view.appendHtml(self._render(event))
            self._scroll_to_end()

    def log(self, message: str, *, pair: str = "", level: str = "info") -> None:
        """Convenience for application-level messages that belong to no pair."""
        self.append(LogEvent(
            when=datetime.now().timestamp(), pair=pair, level=level, message=message
        ))

    def clear(self) -> None:
        self._events.clear()
        self.view.clear()

    def set_pairs(self, names: list[str]) -> None:
        """Rebuild the pair dropdown, keeping the current selection if it survives."""
        current = self.pair_combo.currentText()
        self.pair_combo.blockSignals(True)
        self.pair_combo.clear()
        self.pair_combo.addItem(ALL_PAIRS)
        for name in names:
            self.pair_combo.addItem(name)
        index = self.pair_combo.findText(current)
        self.pair_combo.setCurrentIndex(index if index >= 0 else 0)
        self.pair_combo.blockSignals(False)
        self._rebuild()

    # ---------- filtering ----------

    def _matches(self, event: LogEvent) -> bool:
        pair = self.pair_combo.currentText()
        if pair != ALL_PAIRS and event.pair != pair:
            return False
        floor = _LEVELS[self.level_combo.currentIndex()][1]
        if LEVEL_RANK.get(event.level, 0) < floor:
            return False
        needle = self.filter_edit.text().strip().lower()
        if needle:
            return needle in event.message.lower() or needle in event.pair.lower()
        return True

    def _rebuild(self) -> None:
        self.view.clear()
        for event in self._events:
            if self._matches(event):
                self.view.appendHtml(self._render(event))
        self._scroll_to_end()

    # ---------- rendering ----------

    @staticmethod
    def _pair_color(pair: str) -> str:
        # sum of code points, not hash(): PYTHONHASHSEED randomises str hashes
        # per process, which would repaint every pair on each launch
        return _PAIR_COLORS[sum(pair.encode("utf-8")) % len(_PAIR_COLORS)]

    def _render(self, event: LogEvent) -> str:
        stamp = datetime.fromtimestamp(event.when).strftime("%H:%M:%S")
        parts = [f'<span style="color:{_TIME_COLOR};">[{stamp}]</span>']
        if event.pair:
            parts.append(
                f'<span style="color:{self._pair_color(event.pair)};">'
                f'{escape(event.pair)}</span>'
            )
        color = (_COMMAND_COLOR if event.message.startswith("$")
                 else _LEVEL_COLORS.get(event.level, _LEVEL_COLORS["info"]))
        parts.append(f'<span style="color:{color};">{escape(event.message)}</span>')
        return " ".join(parts)

    def _scroll_to_end(self) -> None:
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.maximum())
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_log_panel.py -v`
Expected: PASS, all tests

- [ ] **Step 5: Commit**

```bash
git add src/unisonmaster/log_panel.py tests/test_log_panel.py
git commit -m "feat: LogPanel widget with pair, level and substring filters

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 5: Move `MainWindow` onto `LogPanel`

**Files:**
- Modify: `src/unisonmaster/main_window.py` (delete lines 20-29 constants, 96-124 log widgets, 305-351 log methods; add the shim)
- Modify: `tests/test_main_window.py` (delete the migrated tests)

**Interfaces:**
- Consumes: `LogPanel` from Task 4, `LogEvent` from Task 2.
- Produces:
  - `MainWindow.log_panel: LogPanel`
  - `MainWindow.log(text: str, raw: bool = False) -> None` — unchanged signature, 27 existing call sites keep working
  - `MainWindow.log_event(pair: str, level: str, message: str) -> None` — Task 6 calls it

- [ ] **Step 1: Delete the migrated tests**

In `tests/test_main_window.py`, delete these seven tests, which now live in `tests/test_log_panel.py` or `tests/test_log_model.py`:

`test_line_color_file_named_error_is_not_red`, `test_line_color_path_with_failed_is_not_red`, `test_line_color_fatal_error_is_red`, `test_line_color_skipped_deletion_is_warning`, `test_line_color_command_is_blue`, `test_line_color_success_is_green`, `test_log_filter_hides_nonmatching_lines`, `test_log_filter_applies_to_new_lines`, `test_clear_log_empties_buffer_and_view`.

Then add one test that the shim still routes to the panel:

```python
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
```

- [ ] **Step 2: Run to verify the new tests fail**

Run: `.venv/bin/python -m pytest tests/test_main_window.py -v`
Expected: FAIL, `AttributeError: 'MainWindow' object has no attribute 'log_panel'`

- [ ] **Step 3: Rewrite the logging half of `MainWindow`**

In `src/unisonmaster/main_window.py`:

Delete the constants block at lines 22-29 (`_ERROR_WORDS`, `_WARN_WORDS`, `_SUCCESS_SNIPPETS`, `_TOKEN_STRIP` and their comment). Keep `PROGRESS_CYCLE_MS`.

Replace the imports at lines 3-12 with:

```python
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QMainWindow, QMessageBox, QProgressBar, QPushButton,
    QScrollArea, QSplitter, QVBoxLayout, QWidget,
)
```

and add to the local imports:

```python
from .log_model import LogEvent
from .log_panel import LogPanel
```

Replace the whole log-widget block (lines 96-124, from `self.log_view = QPlainTextEdit()` through `log_layout.addWidget(self.log_view)`) with:

```python
        self.log_panel = LogPanel()
```

Update the splitter to use it:

```python
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(top)
        splitter.addWidget(self.log_panel)
        splitter.setSizes([340, 180])
```

Delete `_line_color`, `_matches_filter`, `_scroll_log_to_end`, `_apply_log_filter` and `_clear_log` (lines 305-351), and replace `log` with:

```python
    def log(self, text: str, raw: bool = False):
        """Application-level message with no pair attached.

        `raw` is accepted and ignored: it used to suppress the timestamp, and
        the panel now stamps every line. Kept so the existing call sites need
        no change.
        """
        for line in text.rstrip().splitlines():
            if line.strip():
                self.log_panel.log(line)

    def log_event(self, pair: str, level: str, message: str):
        """A classified line from one pair's unison process."""
        self.log_panel.append(LogEvent(
            when=datetime.now().timestamp(), pair=pair, level=level, message=message
        ))
```

- [ ] **Step 4: Keep the pair dropdown in sync**

In `_add_row`, after `self.update_toolbar()`, and in `remove_row`, after `self.update_toolbar()`, add:

```python
        self.log_panel.set_pairs([r.display_name() for r in self.rows])
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_main_window.py -v`
Expected: PASS

- [ ] **Step 6: Run the full suite**

Run: `.venv/bin/python -m pytest`
Expected: PASS. Confirm no stale references survive:

Run: `grep -n "log_view\|_log_entries\|_line_color" src/ -r`
Expected: no output

- [ ] **Step 7: Commit**

```bash
git add src/unisonmaster/main_window.py tests/test_main_window.py
git commit -m "refactor: MainWindow delegates logging to LogPanel

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 6: `SyncEngine` emits classified events

**Files:**
- Modify: `src/unisonmaster/sync_engine.py` (`_handle_line`, `_start_unison`, `_on_finished`, `_on_error`)
- Modify: `tests/test_profile_row.py:10-21` (`StubMain` gains `log_event`)
- Test: `tests/test_profile_row.py`

**Interfaces:**
- Consumes: `log_model.classify`, `log_model.command_summary`, `MainWindow.log_event` from Task 5.
- Produces: no new public API. `StubMain.events` becomes available to later tests in that file.

- [ ] **Step 1: Teach the test stub the new call**

In `tests/test_profile_row.py`, replace `StubMain` (lines 10-21) with:

```python
class StubMain:
    def __init__(self):
        self.lines: list[str] = []
        self.events: list[tuple[str, str, str]] = []

    def log(self, text, raw=False):
        self.lines.append(text)

    def log_event(self, pair, level, message):
        self.events.append((pair, level, message))
        self.lines.append(message)

    def report_progress(self, row, pct, detail):
        pass

    def persist(self):
        pass
```

- [ ] **Step 2: Write the failing tests**

Append to `tests/test_profile_row.py`:

```python
# ---------- classified log events ----------


def test_file_action_is_translated_into_an_event(row):
    row.engine._handle_line("[END] copying photos/a.jpg")
    assert row.main.events[-1] == ("Test", "ok", "↑ Copied photos/a.jpg")


def test_held_deletion_is_logged_as_a_warning(row):
    row.engine._handle_line(
        "skipped: oldset/x.txt (would delete a file with nodeletion set)")
    assert row.main.events[-1] == (
        "Test", "warn", "⚠ Held back deletion of oldset/x.txt")


def test_bgn_lines_produce_no_event(row):
    before = len(row.main.events)
    row.engine._handle_line("[BGN] copying photos/a.jpg")
    assert len(row.main.events) == before


def test_unknown_line_is_passed_through_verbatim(row):
    row.engine._handle_line("some future unison message")
    assert row.main.events[-1] == ("Test", "info", "some future unison message")


def test_start_logs_the_short_command_summary(row, monkeypatch, tmp_path):
    monkeypatch.setattr(row.engine, "_start_process", lambda proc, args: None)
    row.engine._start_unison(watch=False)
    summary = [m for _p, _l, m in row.main.events if m.startswith("$ unison")]
    assert summary, "no command summary logged"
    assert len(summary[-1]) < 120
    assert "-sshargs" not in summary[-1]
```

- [ ] **Step 3: Run to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_profile_row.py -k "translated or held_deletion or bgn_lines or passed_through or command_summary" -v`
Expected: FAIL — events list stays empty because `_handle_line` still calls `main.log`

- [ ] **Step 4: Add a `_start_process` seam and use `classify`**

In `src/unisonmaster/sync_engine.py`, extend the imports:

```python
from .log_model import classify, command_summary
```

and add `load_settings` to the config import:

```python
from .config import POLL_INTERVAL_SEC, load_settings
```

Add this one-line seam so the start path is testable without spawning unison — put it directly above `_start_unison`:

```python
    def _start_process(self, proc: QProcess, args: list[str]):
        """Isolated so tests can drive _start_unison without spawning unison."""
        proc.start("unison", args)
```

In `_start_unison`, replace:

```python
        self.main.log(f"$ unison {' '.join(args)}")
        proc.start("unison", args)
```

with:

```python
        self.main.log_event(self.view.display_name(), "info", command_summary(
            self.profile,
            watch=watch,
            guard=load_settings()["deletion_guard"],
        ))
        self._start_process(proc, args)
```

Also replace the "already running" message at the top of `_start_unison`:

```python
            self.main.log_event(
                self.view.display_name(), "warn", "A process is already running.")
```

In `_handle_line`, replace every `self.main.log(line, raw=True)` (three occurrences: the `Connected [` branch, the `Nothing to do` branch, and the final line of the method) with a call to this new helper, and add the helper directly beneath `_handle_line`:

```python
    def _emit(self, line: str):
        """Classify one raw unison line and hand it to the log."""
        result = classify(line, elapsed=time.monotonic() - self._start_time)
        if result is None:
            return
        level, message = result
        self.main.log_event(self.view.display_name(), level, message)
```

So the three sites become `self._emit(line)`.

In `_on_finished`, replace:

```python
        self.main.log(f"[{self.view.display_name()}] unison exited (code {code}).")
```

with:

```python
        if code not in (0, 1):
            self.main.log_event(
                self.view.display_name(), "error", f"✕ unison exited (code {code})")
```

Exit codes 0 and 1 are both normal outcomes — 1 only means "some items were skipped", which is the expected result when the deletion guard holds something back — so they no longer produce a log line at all; `Synced`/`Already up to date` already said what happened.

Replace the retry message:

```python
        self.main.log_event(
            self.view.display_name(), "warn", f"↻ Watch interrupted, retrying in {delay} s")
```

Replace the fsmonitor fallback message with:

```python
            self.main.log_event(
                self.view.display_name(), "warn",
                "⚠ 'unison-fsmonitor' is missing on one side — falling back to "
                f"polling every {POLL_INTERVAL_SEC} s",
            )
```

In `_on_error`, replace:

```python
            self.main.log("ERROR: could not run 'unison'. Is it installed?")
```

with:

```python
            self.main.log_event(
                self.view.display_name(), "error",
                "✕ Could not run 'unison' — is it installed?")
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_profile_row.py -v`
Expected: PASS, all 60+ tests in the file

- [ ] **Step 6: Run the full suite**

Run: `.venv/bin/python -m pytest`
Expected: PASS

- [ ] **Step 7: Commit**

```bash
git add src/unisonmaster/sync_engine.py tests/test_profile_row.py
git commit -m "feat: sync engine emits classified, pair-tagged log events

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 7: The icon set

**Files:**
- Create: `src/unisonmaster/icons.py`
- Modify: `src/unisonmaster/config.py` (add `ICON_DIR`)
- Modify: `src/unisonmaster/app.py` (call `ensure_icons()`)
- Test: `tests/test_icons.py`

**Interfaces:**
- Consumes: `config.CONFIG_DIR`.
- Produces, for Task 8:
  - `ICONS: dict[str, str]` — name → SVG source containing the `@C@` colour placeholder
  - `ensure_icons() -> None` — writes the neutral variant of every icon
  - `icon(name: str, color: str = NEUTRAL) -> QIcon` — cached per `(name, color)`
  - `icon_path(name: str, color: str = NEUTRAL) -> str` — for QSS references
  - `NEUTRAL: str = "#9aa3b2"`
  - `STATE_ICONS: dict[str, str]` and `STATE_COLORS: dict[str, str]`, both keyed by the six state names `idle`, `connect`, `running`, `watching`, `retry`, `error`

- [ ] **Step 1: Write the failing test**

Create `tests/test_icons.py`:

```python
"""Generated SVG icon set."""

import pytest

from unisonmaster import icons


@pytest.fixture(autouse=True)
def icon_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(icons, "ICON_DIR", tmp_path / "icons")
    icons._CACHE.clear()
    yield tmp_path / "icons"
    icons._CACHE.clear()


def test_every_icon_source_carries_the_colour_placeholder():
    for name, source in icons.ICONS.items():
        assert "@C@" in source, f"{name} has no @C@ placeholder"


def test_every_icon_source_is_an_svg():
    for name, source in icons.ICONS.items():
        assert source.startswith("<svg"), f"{name} is not an svg"
        assert source.rstrip().endswith("</svg>"), f"{name} is unterminated"


def test_every_state_has_an_icon_and_a_colour():
    for state in ("idle", "connect", "running", "watching", "retry", "error"):
        assert state in icons.STATE_ICONS
        assert state in icons.STATE_COLORS
        assert icons.STATE_ICONS[state] in icons.ICONS


def test_all_card_action_icons_exist():
    for name in ("sync", "watch", "filter", "merge", "edit", "trash",
                 "folder", "server", "swap", "more"):
        assert name in icons.ICONS


def test_ensure_icons_writes_every_file(icon_dir):
    icons.ensure_icons()
    for name in icons.ICONS:
        assert (icon_dir / f"{name}-{icons.NEUTRAL.lstrip('#')}.svg").exists()


def test_written_svg_has_the_colour_substituted(icon_dir):
    icons.ensure_icons()
    text = (icon_dir / f"sync-{icons.NEUTRAL.lstrip('#')}.svg").read_text()
    assert "@C@" not in text
    assert icons.NEUTRAL in text


def test_icon_path_creates_a_colour_variant_on_demand(icon_dir):
    path = icons.icon_path("watch", "#2f9e44")
    assert path.endswith("watch-2f9e44.svg")
    assert "#2f9e44" in open(path).read()


def test_icon_is_cached_per_name_and_colour(qapp, icon_dir):
    first = icons.icon("sync")
    second = icons.icon("sync")
    assert first is second
    assert icons.icon("sync", "#ff0000") is not first


def test_icon_returns_a_usable_qicon(qapp, icon_dir):
    assert not icons.icon("sync").isNull()


def test_unknown_icon_name_raises(qapp, icon_dir):
    with pytest.raises(KeyError):
        icons.icon("no-such-icon")
```

- [ ] **Step 2: Run to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_icons.py -v`
Expected: collection error, `ImportError: cannot import name 'icons'`

- [ ] **Step 3: Add `ICON_DIR` to config**

In `src/unisonmaster/config.py`, after the `APP_ICON_SVG` line:

```python
ICON_DIR = CONFIG_DIR / "icons"
```

- [ ] **Step 4: Write `icons.py`**

Create `src/unisonmaster/icons.py`:

```python
"""Generated SVG icon set.

Written to ~/.config/UnisonMaster/icons/ at startup, the same way config.py
already generates check.svg and app-icon.svg — QSS cannot embed SVG data and
Qt needs a file path. Hand-written sources mean no icon-theme dependency and
identical rendering on every distro.

Sources carry an @C@ placeholder wherever a colour belongs, so one source
serves every colour variant a state needs.
"""

from PySide6.QtGui import QIcon

from .config import ICON_DIR

NEUTRAL = "#9aa3b2"

_STROKE = ('fill="none" stroke="@C@" stroke-width="2" '
           'stroke-linecap="round" stroke-linejoin="round"')


def _svg(body: str) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
            f'{_STROKE}>{body}</svg>')


ICONS: dict[str, str] = {
    # actions
    "sync": _svg('<polyline points="23 4 23 10 17 10"/>'
                 '<polyline points="1 20 1 14 7 14"/>'
                 '<path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10'
                 'M1 14l4.64 4.36A9 9 0 0 0 20.49 15"/>'),
    "watch": _svg('<circle cx="12" cy="12" r="2"/>'
                  '<path d="M16.24 7.76a6 6 0 0 1 0 8.49m-8.48 0a6 6 0 0 1 0-8.49"/>'
                  '<path d="M19.07 4.93a10 10 0 0 1 0 14.14'
                  'm-14.14 0a10 10 0 0 1 0-14.14"/>'),
    "filter": _svg('<polygon points="22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3"/>'),
    "merge": _svg('<circle cx="18" cy="18" r="3"/><circle cx="6" cy="6" r="3"/>'
                  '<path d="M6 21V9a9 9 0 0 0 9 9"/>'),
    "edit": _svg('<path d="M12 20h9"/>'
                 '<path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4z"/>'),
    "trash": _svg('<polyline points="3 6 5 6 21 6"/>'
                  '<path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6'
                  'm3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>'
                  '<line x1="10" y1="11" x2="10" y2="17"/>'
                  '<line x1="14" y1="11" x2="14" y2="17"/>'),
    "more": _svg('<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/>'
                 '<circle cx="19" cy="12" r="1"/>'),
    # path decoration
    "folder": _svg('<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5'
                   'a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>'),
    "server": _svg('<rect x="2" y="2" width="20" height="8" rx="2"/>'
                   '<rect x="2" y="14" width="20" height="8" rx="2"/>'
                   '<line x1="6" y1="6" x2="6.01" y2="6"/>'
                   '<line x1="6" y1="18" x2="6.01" y2="18"/>'),
    "swap": _svg('<polyline points="17 1 21 5 17 9"/><path d="M3 5h18"/>'
                 '<polyline points="7 23 3 19 7 15"/><path d="M21 19H3"/>'),
    # states
    "idle": _svg('<circle cx="12" cy="12" r="8"/>'),
    "plug": _svg('<path d="M12 22v-5"/><path d="M9 7V2M15 7V2"/>'
                 '<path d="M6 7h12v3a6 6 0 0 1-12 0z"/>'),
    "clock": _svg('<path d="M1 4v6h6"/>'
                  '<path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"/>'
                  '<path d="M12 8v4l3 2"/>'),
    "alert": _svg('<circle cx="12" cy="12" r="9"/>'
                  '<line x1="12" y1="8" x2="12" y2="13"/>'
                  '<line x1="12" y1="16.5" x2="12.01" y2="16.5"/>'),
    "warn": _svg('<path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94'
                 'a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/>'
                 '<line x1="12" y1="9" x2="12" y2="13"/>'
                 '<line x1="12" y1="17" x2="12.01" y2="17"/>'),
}

# the card's six states, mapped onto distinct shapes so the state is legible
# without colour vision and without waiting for a tooltip
STATE_ICONS = {
    "idle": "idle",
    "connect": "plug",
    "running": "sync",
    "watching": "watch",
    "retry": "clock",
    "error": "alert",
}

STATE_COLORS = {
    "idle": "#8b93a1",
    "connect": "#7ec8ff",
    "running": "#f0a24b",
    "watching": "#2f9e44",
    "retry": "#f0a24b",
    "error": "#ff6b6b",
}

_CACHE: dict[tuple[str, str], QIcon] = {}


def icon_path(name: str, color: str = NEUTRAL) -> str:
    """Path to the SVG for this name/colour, writing it on first request."""
    source = ICONS[name]
    ICON_DIR.mkdir(parents=True, exist_ok=True)
    path = ICON_DIR / f"{name}-{color.lstrip('#')}.svg"
    if not path.exists():
        path.write_text(source.replace("@C@", color))
    return path.as_posix()


def icon(name: str, color: str = NEUTRAL) -> QIcon:
    """A QIcon for this name/colour, cached for the life of the process."""
    key = (name, color)
    if key not in _CACHE:
        _CACHE[key] = QIcon(icon_path(name, color))
    return _CACHE[key]


def ensure_icons() -> None:
    """Write the neutral variant of every icon, so QSS can reference it."""
    for name in ICONS:
        icon_path(name)
```

- [ ] **Step 5: Call it at startup**

In `src/unisonmaster/app.py`, alongside the existing `ensure_assets()` call, add:

```python
from .icons import ensure_icons
```

and call `ensure_icons()` immediately after `ensure_assets()`.

- [ ] **Step 6: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_icons.py -v`
Expected: PASS, all tests

- [ ] **Step 7: Commit**

```bash
git add src/unisonmaster/icons.py src/unisonmaster/config.py src/unisonmaster/app.py tests/test_icons.py
git commit -m "feat: generated SVG icon set with per-state shapes

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 8: The compact card

**Files:**
- Modify: `src/unisonmaster/profile_row.py` (`__init__`, `_refresh_label`, `_set_status`; add `_short_paths`, `_build_menu`, `_copy_command`, `_open_local`)
- Modify: `src/unisonmaster/style.py` (card, icon-button and stripe rules)
- Test: `tests/test_profile_row.py`

**Interfaces:**
- Consumes: `icons.icon`, `icons.STATE_ICONS`, `icons.STATE_COLORS`, `unison_cmd.build_argv`.
- Produces: no new API for other tasks. All the attribute names listed under Global Constraints keep working.

This is the riskiest task in the plan: `tests/test_profile_row.py` drives this widget. Run that file after every step, not just at the end.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_profile_row.py`:

```python
# ---------- compact card ----------


def test_remote_label_drops_the_ssh_uri_noise(row):
    text = row.remote_label.text()
    assert "ssh://" not in text
    assert "dev@" not in text
    assert "example" in text and "/ws/Test" in text


def test_full_uri_survives_in_the_tooltip(row):
    assert "ssh://dev@example:22" in row.remote_label.toolTip()


def test_home_paths_render_with_a_tilde(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", "/home/x")
    r = ProfileRow(StubMain(), {**PROFILE, "local": "/home/x/proj"})
    assert "~/proj" in r.remote_label.text()
    r.engine._retry_timer.stop()
    r.deleteLater()


def test_status_icon_changes_shape_per_state(row):
    seen = set()
    for state in ("idle", "connect", "running", "watching", "retry", "error"):
        row._set_status(state)
        seen.add(row.status.toolTip())
    assert len(seen) == 6


def test_progress_and_activity_are_hidden_when_idle(row):
    row._set_status("idle")
    assert row.progress_bar.isHidden()
    assert row.activity_label.isHidden()


def test_state_label_still_reports_state(row):
    row._set_status("watching")
    assert "Watching" in row.state_label.text()


def test_overflow_menu_has_the_three_entries(row):
    labels = [a.text() for a in row.menu_btn.menu().actions() if a.text()]
    assert any("local folder" in t.lower() for t in labels)
    assert any("command" in t.lower() for t in labels)
    assert any("remove" in t.lower() for t in labels)


def test_delete_is_not_a_bare_button_anymore(row):
    from PySide6.QtWidgets import QPushButton
    texts = [b.text() for b in row.findChildren(QPushButton)]
    assert "Delete" not in texts


def test_copy_command_puts_the_full_argv_on_the_clipboard(row, qapp):
    row._copy_command()
    text = qapp.clipboard().text()
    assert text.startswith("unison ")
    assert "-batch" in text and "-sshargs" in text


def test_secondary_buttons_are_icon_only(row):
    assert row.ignores_btn.text() == ""
    assert row.conflicts_btn.text() == ""
    assert row.ignores_btn.toolTip()
    assert row.conflicts_btn.toolTip()


def test_primary_buttons_keep_their_labels(row):
    assert row.sync_btn.text() == "Sync"
    assert row.watch_btn.text() == "Watch"


def test_pending_badge_still_appears_and_hides(row):
    row.engine._pending_deletions = {("a.txt", "local"), ("b.txt", "remote")}
    row.on_pending_changed()
    assert not row.pending_btn.isHidden()
    assert "2" in row.pending_btn.text()
    row.engine._pending_deletions = set()
    row.on_pending_changed()
    assert row.pending_btn.isHidden()
```

- [ ] **Step 2: Run to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_profile_row.py -k "compact or ssh_uri or tilde or icon or menu or copy_command or icon_only" -v`
Expected: FAIL, `AttributeError: 'ProfileRow' object has no attribute 'menu_btn'` among others

- [ ] **Step 3: Rewrite `ProfileRow.__init__`**

In `src/unisonmaster/profile_row.py`, extend the imports:

```python
from PySide6.QtCore import QProcess, Qt, QUrl
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFrame, QHBoxLayout, QLabel, QMenu, QMessageBox,
    QProgressBar, QPushButton, QVBoxLayout,
)

from .icons import STATE_COLORS, STATE_ICONS, icon
from .unison_cmd import build_argv
```

Replace everything in `__init__` from `self.ignores_btn = QPushButton("Ignores")` down to the end of the method with:

```python
        self.ignores_btn = self._icon_button("filter", "Ignore patterns")
        self.conflicts_btn = self._icon_button(
            "merge", "Inspect files changed on both sides and pick a direction")
        self.edit_btn = self._icon_button("edit", "Edit this pair")

        self.sync_btn = QPushButton(icon("sync", "#ffffff"), "Sync")
        self.sync_btn.setObjectName("accent")
        self.watch_btn = QPushButton(icon("watch", "#ffffff"), "Watch")
        self.watch_btn.setCheckable(True)
        self.watch_btn.setObjectName("watch")
        self.watch_btn.setToolTip("Keep this pair continuously in sync")

        self.menu_btn = self._icon_button("more", "More actions")
        self.menu_btn.setMenu(self._build_menu())

        self.pending_btn = QPushButton()
        self.pending_btn.setObjectName("danger")
        self.pending_btn.setToolTip(
            "Deletions held back by the deletion guard — click to review")
        self.pending_btn.hide()
        self.pending_btn.clicked.connect(self._open_deletions_dialog)

        self.ignores_btn.clicked.connect(self.edit_ignores)
        self.conflicts_btn.clicked.connect(self.manage_conflicts)
        self.edit_btn.clicked.connect(self.edit_profile)
        self.sync_btn.clicked.connect(self.run_sync)
        self.watch_btn.clicked.connect(self.toggle_watch)

        self.select_box = QCheckBox()
        self.select_box.setToolTip("Include in 'selection' actions")

        # everything on one line: name on the left, state and actions right
        header = QHBoxLayout()
        header.setSpacing(6)
        header.addWidget(self.select_box)
        header.addWidget(self.status)
        header.addWidget(self.local_label)
        header.addStretch()
        header.addWidget(self.state_label)
        header.addSpacing(6)
        for b in (self.ignores_btn, self.conflicts_btn, self.edit_btn):
            header.addWidget(b)
        header.addSpacing(4)
        header.addWidget(self.sync_btn)
        header.addWidget(self.watch_btn)
        header.addWidget(self.menu_btn)

        pending_row = QHBoxLayout()
        pending_row.addWidget(self.pending_btn)
        pending_row.addStretch()

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(6)
        self.progress_bar.hide()

        self.activity_label = ElidedLabel()
        self.activity_label.setObjectName("subtle")
        self.activity_label.hide()

        body = QVBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(5)
        body.addLayout(header)
        body.addWidget(self.remote_label)
        body.addLayout(pending_row)
        body.addWidget(self.progress_bar)
        body.addWidget(self.activity_label)

        # state-coloured stripe down the left edge, readable at a glance
        self.stripe = QFrame()
        self.stripe.setObjectName("stripe")
        self.stripe.setFixedWidth(3)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 9, 14, 9)
        layout.setSpacing(11)
        layout.addWidget(self.stripe)
        layout.addLayout(body)

        self._set_status("idle")
```

Delete the old `self._set_status("idle")` call higher up in `__init__` (it now runs last, once the stripe exists) but keep the `self.status` / `self.state_label` construction above it.

- [ ] **Step 4: Add the new helper methods**

Add these to `ProfileRow`, directly after `__init__`:

```python
    @staticmethod
    def _icon_button(name: str, tip: str) -> QPushButton:
        btn = QPushButton(icon(name), "")
        btn.setObjectName("iconbtn")
        btn.setToolTip(tip)
        return btn

    def _build_menu(self) -> QMenu:
        menu = QMenu(self)
        open_action = QAction(icon("folder"), "Open local folder", self)
        open_action.triggered.connect(self._open_local)
        copy_action = QAction(icon("sync"), "Copy full command", self)
        copy_action.triggered.connect(self._copy_command)
        remove_action = QAction(icon("trash", "#ff6b6b"), "Remove pair…", self)
        remove_action.triggered.connect(self.delete_profile)
        menu.addAction(open_action)
        menu.addAction(copy_action)
        menu.addSeparator()
        menu.addAction(remove_action)
        return menu

    def _open_local(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.profile["local"]))

    def _copy_command(self):
        """The command that would run right now, given this profile and the
        current settings — available whether or not a sync is in flight."""
        argv = build_argv(self.profile, watch=False, poll_fallback=False)
        QApplication.clipboard().setText("unison " + " ".join(argv))
        self.main.log(f"Full unison command for {self.display_name()} copied "
                      "to the clipboard.")
```

- [ ] **Step 5: Shorten the path label**

Replace `_refresh_label`:

```python
    def _refresh_label(self):
        p = self.profile
        self.local_label.setText(f"<b>{escape(self.display_name())}</b>")
        port = f":{p['port']}" if p["port"] != 22 else ""
        self.remote_label.setText(
            f"{short_path(p['local'])}  ⇄  {p['host']}{port} {p['remote']}"
        )
        self.remote_label.setToolTip(
            f"{p['local']}\n⇄ ssh://{p['user']}@{p['host']}:{p['port']}/{p['remote']}"
        )
```

`short_path` comes from `log_model` — the same rule the log's command summary uses, so the two can't drift. Add it to the imports added in Step 3:

```python
from .log_model import short_path
```

- [ ] **Step 6: Draw the state as a shape**

Replace `_set_status`:

```python
    def _set_status(self, state: str):
        tips = {"idle": "Idle", "connect": "Connecting…", "running": "Syncing…",
                "watching": "Watching for changes",
                "retry": "Connection lost — retrying",
                "error": "Last attempt failed"}
        self._state = state
        color = STATE_COLORS[state]
        self.status.setPixmap(
            icon(STATE_ICONS[state], color).pixmap(15, 15))
        self.status.setToolTip(tips[state])
        self.stripe.setStyleSheet(f"background: {color}; border-radius: 2px;")
        self._render_state_label()
```

`self.status` is still a `QLabel` — it now carries a pixmap instead of the `●` character, so every test that reads `row.status.toolTip()` keeps working.

- [ ] **Step 7: Add the stylesheet rules**

In `src/unisonmaster/style.py`, add before the closing `"""`:

```css
QPushButton#iconbtn {
    background: transparent; border: 1px solid transparent;
    border-radius: 6px; padding: 4px 6px;
}
QPushButton#iconbtn:hover { background: #333a43; border-color: #3a414b; }
QPushButton#iconbtn::menu-indicator { image: none; width: 0; }
QFrame#stripe { border: none; }
QMenu {
    background: #2b3138; border: 1px solid #3a414b; border-radius: 8px;
    padding: 5px 0;
}
QMenu::item { padding: 6px 16px; }
QMenu::item:selected { background: #2f6feb; }
QMenu::separator { height: 1px; background: #3a414b; margin: 4px 0; }
```

- [ ] **Step 8: Run the card tests**

Run: `.venv/bin/python -m pytest tests/test_profile_row.py -v`
Expected: PASS, every test in the file including all pre-existing ones

- [ ] **Step 9: Run the full suite**

Run: `.venv/bin/python -m pytest`
Expected: PASS

- [ ] **Step 10: Look at it**

Run: `./run.sh`
Confirm by eye: idle cards are two rows; the stripe and state glyph change together when you press Sync; the ⋯ menu opens with three entries; tooltips appear on the three icon buttons.

- [ ] **Step 11: Commit**

```bash
git add src/unisonmaster/profile_row.py src/unisonmaster/style.py tests/test_profile_row.py
git commit -m "feat: compact folder-pair card with a state icon and overflow menu

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 9: Split the settings dialog

**Files:**
- Modify: `src/unisonmaster/dialogs.py:112-188` (`SettingsDialog`)
- Test: `tests/test_settings_dialog.py`

**Interfaces:**
- Consumes: nothing new.
- Produces: `SettingsDialog.advanced_box: QGroupBox`. The `settings()` return value is unchanged — all six keys.

- [ ] **Step 1: Write the failing tests**

Replace the contents of `tests/test_settings_dialog.py` with:

```python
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
    stored = {**DEFAULT_SETTINGS, "fast_ciphers": True, "large_file_resume": False}
    dlg = SettingsDialog(None, stored)
    assert not dlg.advanced_box.isChecked()
    assert dlg.settings() == stored
    dlg.deleteLater()


def test_advanced_opens_when_a_non_default_value_is_stored(qapp):
    dlg = SettingsDialog(None, {**DEFAULT_SETTINGS, "large_file_resume": True})
    assert dlg.advanced_box.isChecked()
    dlg.deleteLater()
```

- [ ] **Step 2: Run to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_settings_dialog.py -v`
Expected: FAIL, `AttributeError: 'SettingsDialog' object has no attribute 'advanced_box'`

- [ ] **Step 3: Rebuild the layout**

In `src/unisonmaster/dialogs.py`, add `QGroupBox` to the widget imports. Replace the layout half of `SettingsDialog.__init__` — everything from `form = QFormLayout()` through `layout.addWidget(buttons)` — with:

```python
        primary = QFormLayout()
        primary.addRow(self.deletion_guard_box)
        primary.addRow(self.compression_box)
        primary.addRow("Parallel transfers:", self.threads_spin)

        advanced_form = QFormLayout()
        advanced_form.addRow(self.ciphers_box)
        advanced_form.addRow(self.resume_box)
        advanced_form.addRow("Large-file threshold:", self.threshold_spin)

        # checkable group box = a disclosure: collapsed unless something in
        # it is already off its default, so a non-default never hides
        self.advanced_box = QGroupBox("Advanced")
        self.advanced_box.setCheckable(True)
        self.advanced_box.setLayout(advanced_form)
        non_default = (
            self.ciphers_box.isChecked() != DEFAULT_SETTINGS["fast_ciphers"]
            or self.resume_box.isChecked() != DEFAULT_SETTINGS["large_file_resume"]
        )
        self.advanced_box.setChecked(non_default)

        info = QLabel("Applies to all pairs the next time a sync or watch starts.")
        info.setObjectName("subtle")
        info.setWordWrap(True)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(primary)
        layout.addWidget(self.advanced_box)
        layout.addWidget(info)
        layout.addWidget(buttons)
```

Add the import `from .config import DEFAULT_SETTINGS` at the top of `dialogs.py`.

A checkable `QGroupBox` disables its children when unchecked, which would make `settings()` still read their values correctly — the widgets keep their state, only their interactivity changes. That is the behaviour the round-trip tests assert.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_settings_dialog.py -v`
Expected: PASS

- [ ] **Step 5: Run the full suite**

Run: `.venv/bin/python -m pytest`
Expected: PASS, every test in the project

- [ ] **Step 6: Verify no settings drift**

Open the app, open Settings, press OK without touching anything, then:

Run: `cat ~/.config/UnisonMaster/settings.json`
Expected: the same six keys with the same values as before the change (`max_threads: 40`, `deletion_guard: false` for this user).

- [ ] **Step 7: Commit**

```bash
git add src/unisonmaster/dialogs.py tests/test_settings_dialog.py
git commit -m "feat: settings dialog splits into primary and advanced sections

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 10: Update the README

**Files:**
- Modify: `README.md`

- [ ] **Step 1: Update the two stale feature bullets**

In `README.md`, replace the **Live log** bullet with:

```markdown
- **Live log** — every line tagged with the pair it came from (colour-coded) and translated out of unison's jargon: `[END] copying x` reads *Copied x*, held deletions read *Held back deletion of …*. Filter by pair, by severity (all / warnings and errors / errors only), or by substring. The ~600-character unison command line is summarised to one readable line; the full argv is on the card's ⋯ menu.
```

Replace the **Folder pairs** bullet with:

```markdown
- **Folder pairs** — local folder ⇄ `ssh://user@host:port/path`, managed as compact cards with a per-pair name, a state icon and colour stripe, and actions on the title line. Ignores, conflicts and edit are icon buttons; *Open local folder*, *Copy full command* and *Remove pair* live in the ⋯ menu.
```

- [ ] **Step 2: Fix the command-line section**

The `### How the Unison command is built` section still shows the raw invocation. Add this sentence directly beneath its heading:

```markdown
This is what actually runs. The log shows a one-line summary instead; use *Copy full command* in a card's ⋯ menu to get the real argv on your clipboard.
```

- [ ] **Step 3: Commit**

```bash
git add README.md
git commit -m "docs: README covers the tagged log and compact cards

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

## Final verification

- [ ] Run the full suite: `.venv/bin/python -m pytest -v` — all green
- [ ] Confirm `log_model` stayed pure: `grep -c PySide6 src/unisonmaster/log_model.py` → `0`
- [ ] Confirm the old log internals are gone: `grep -rn "log_view\|_log_entries\|_line_color\|_ERROR_WORDS" src/` → no output
- [ ] Confirm no second argv builder survives: `grep -rn "_unison_args" src/` → no output
- [ ] Launch `./run.sh` and run one real sync against `johnwick:2222`, watching for: the one-line command summary, pair-tagged translated output, the level dropdown filtering, the state icon and stripe tracking the sync, and the ⋯ menu's *Copy full command* producing a pasteable command.
