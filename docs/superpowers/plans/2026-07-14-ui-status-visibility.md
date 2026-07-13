# UI Status Visibility Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make each folder-pair card explain its state in visible text (state label + current-activity line) and show a first-run guide when the list is empty.

**Architecture:** A new pure-text module `status_text.py` formats all label strings (unit-tested without Qt). `ProfileRow` gains a state label in the card header and an eliding activity label under the progress bar, both driven by the existing `_set_status()` state machine and output parser. `MainWindow` gains an empty-state panel toggled by `update_toolbar()`.

**Tech Stack:** Python 3.10+, PySide6, pytest (offscreen Qt via `tests/conftest.py` `qapp` fixture).

**Spec:** `docs/superpowers/specs/2026-07-14-ui-status-visibility-design.md`

## Global Constraints

- Label copy verbatim from the spec: `Idle · synced HH:MM`, `Connecting…`, `Syncing 45%` / `Syncing…`, `Watching (instant)`, `Watching (polling every 30 s)`, `Reconnecting in 10 s`, `Failed — see log`.
- Last-sync timestamp: `HH:MM` when today, `YYYY-MM-DD HH:MM` otherwise; stored in the profile dict as `last_sync` (unix epoch float); missing/corrupt value → plain `Idle`.
- Subtle secondary text uses `setObjectName("subtle")` (styled in `style.py`).
- Long activity paths are middle-elided with Qt elide, not string truncation.
- No changes to the log console, the cycling bottom status bar, or unison arguments.
- Run tests with `python -m pytest tests/ -v` from the repo root.

---

### Task 1: Pure formatting helpers (`status_text.py`)

**Files:**
- Create: `src/unisonmaster/status_text.py`
- Test: `tests/test_status_text.py`

**Interfaces:**
- Produces (used by Tasks 2–3):
  - `state_label(state: str, *, pct: int | None = None, poll: bool = False, retry_secs: int | None = None, last_sync: float | None = None, now: datetime | None = None) -> str`
  - `format_last_sync(epoch: float, now: datetime | None = None) -> str`
  - `transfer_activity(filename: str | None, detail: str) -> str`

- [ ] **Step 1: Write the failing tests**

Create `tests/test_status_text.py`:

```python
"""Card status/activity label formatting."""

from datetime import datetime

from unisonmaster.status_text import format_last_sync, state_label, transfer_activity

NOW = datetime(2026, 7, 14, 15, 0, 0)


def test_last_sync_today_shows_time_only():
    epoch = datetime(2026, 7, 14, 14, 32).timestamp()
    assert format_last_sync(epoch, NOW) == "14:32"


def test_last_sync_other_day_shows_date_and_time():
    epoch = datetime(2026, 7, 13, 23, 5).timestamp()
    assert format_last_sync(epoch, NOW) == "2026-07-13 23:05"


def test_idle_without_last_sync():
    assert state_label("idle") == "Idle"


def test_idle_with_last_sync():
    epoch = datetime(2026, 7, 14, 14, 32).timestamp()
    assert state_label("idle", last_sync=epoch, now=NOW) == "Idle · synced 14:32"


def test_idle_with_corrupt_last_sync_falls_back():
    assert state_label("idle", last_sync="garbage") == "Idle"  # type: ignore[arg-type]


def test_connect():
    assert state_label("connect") == "Connecting…"


def test_running_without_percent():
    assert state_label("running") == "Syncing…"


def test_running_with_percent():
    assert state_label("running", pct=45) == "Syncing 45%"


def test_watching_instant():
    assert state_label("watching") == "Watching (instant)"


def test_watching_polling():
    assert state_label("watching", poll=True) == "Watching (polling every 30 s)"


def test_retry_with_delay():
    assert state_label("retry", retry_secs=10) == "Reconnecting in 10 s"


def test_retry_without_delay():
    assert state_label("retry") == "Reconnecting…"


def test_error():
    assert state_label("error") == "Failed — see log"


def test_transfer_activity_combines_file_speed_eta():
    detail = "0/1 (139 MiB of 2.38 GiB) 2.4 MiB/s 00:13:30 ETA"
    assert (transfer_activity("Copying img_1909.jpg", detail)
            == "Copying img_1909.jpg · 2.4 MiB/s · ETA 00:13:30")


def test_transfer_activity_without_file():
    detail = "0/1 (139 MiB of 2.38 GiB) 2.4 MiB/s 00:13:30 ETA"
    assert transfer_activity(None, detail) == "2.4 MiB/s · ETA 00:13:30"


def test_transfer_activity_unparseable_detail_passed_through():
    assert transfer_activity(None, "something odd") == "something odd"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_status_text.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'unisonmaster.status_text'`

- [ ] **Step 3: Write the implementation**

Create `src/unisonmaster/status_text.py`:

```python
"""Pure text formatting for the card status and activity labels (no Qt)."""

import re
from datetime import datetime

# transfer detail, e.g. "0/1 (139 MiB of 2.38 GiB) 2.4 MiB/s 00:13:30 ETA"
_SPEED_RE = re.compile(r"([\d.]+\s\S+/s)")
_ETA_RE = re.compile(r"(\S+)\s+ETA\s*$")


def format_last_sync(epoch: float, now: datetime | None = None) -> str:
    now = now or datetime.now()
    stamp = datetime.fromtimestamp(epoch)
    if stamp.date() == now.date():
        return stamp.strftime("%H:%M")
    return stamp.strftime("%Y-%m-%d %H:%M")


def state_label(
    state: str,
    *,
    pct: int | None = None,
    poll: bool = False,
    retry_secs: int | None = None,
    last_sync: float | None = None,
    now: datetime | None = None,
) -> str:
    if state == "idle":
        if isinstance(last_sync, (int, float)) and last_sync > 0:
            return f"Idle · synced {format_last_sync(last_sync, now)}"
        return "Idle"
    if state == "connect":
        return "Connecting…"
    if state == "running":
        return f"Syncing {pct}%" if pct is not None else "Syncing…"
    if state == "watching":
        return "Watching (polling every 30 s)" if poll else "Watching (instant)"
    if state == "retry":
        return f"Reconnecting in {retry_secs} s" if retry_secs else "Reconnecting…"
    if state == "error":
        return "Failed — see log"
    return ""


def transfer_activity(filename: str | None, detail: str) -> str:
    parts = [filename] if filename else []
    speed = _SPEED_RE.search(detail)
    if speed:
        parts.append(speed.group(1))
    eta = _ETA_RE.search(detail)
    if eta:
        parts.append(f"ETA {eta.group(1)}")
    return " · ".join(parts) if parts else detail
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_status_text.py -v`
Expected: 16 PASSED

- [ ] **Step 5: Full suite, then commit**

Run: `python -m pytest tests/ -q` — expected: all pass.

```bash
git add src/unisonmaster/status_text.py tests/test_status_text.py
git commit -m "feat: pure formatting helpers for card status labels"
```

---

### Task 2: State label on each card + last-sync persistence

**Files:**
- Modify: `src/unisonmaster/profile_row.py` (imports, `__init__`, `_set_status`, `_start_unison`, `_report_progress`, `_clear_progress`, `_round_ended`, `_on_finished`)
- Test: `tests/test_profile_row.py` (append tests)

**Interfaces:**
- Consumes: `state_label` from Task 1.
- Produces (relied on by Task 3): instance attributes `self._state: str`, `self._pct: int | None`, and method `_render_state_label()` on `ProfileRow`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_profile_row.py`:

```python
def test_state_label_idle_by_default(row):
    assert row.state_label.text() == "Idle"


def test_state_label_shows_retry_delay(row):
    _fail_watch_process(row)
    assert row.state_label.text().startswith("Reconnecting in ")
    assert row.state_label.text().endswith(" s")


def test_state_label_watching_reflects_poll_fallback(row):
    row._set_status("watching")
    assert row.state_label.text() == "Watching (instant)"
    row._poll_fallback = True
    row._set_status("watching")
    assert row.state_label.text() == "Watching (polling every 30 s)"


def test_state_label_running_percent_updates(row):
    row._set_status("connect")
    row._report_progress(45, "0/1 (1 MiB of 2 MiB) 2.4 MiB/s 00:13:30 ETA")
    assert row.state_label.text() == "Syncing 45%"


def test_round_ended_records_last_sync(row):
    assert "last_sync" not in row.profile
    row._round_ended()
    assert row.profile["last_sync"] > 0
    row._set_status("idle")
    assert row.state_label.text().startswith("Idle · synced ")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_profile_row.py -v`
Expected: the 5 new tests FAIL with `AttributeError: 'ProfileRow' object has no attribute 'state_label'` (or similar); all pre-existing tests still pass.

- [ ] **Step 3: Implement the state label**

In `src/unisonmaster/profile_row.py`:

**3a.** Add the import (after the `.dialogs` import line):

```python
from .status_text import state_label, transfer_activity
```

(`transfer_activity` is used in Task 3; importing it now avoids re-touching the line.)

**3b.** In `__init__`, right after `self._start_time = 0.0`, add:

```python
        self._pct: int | None = None    # last transfer percentage this run
        self._retry_secs = 0            # delay shown by the retry label
```

**3c.** In `__init__`, right after the `self.status = QLabel("●")` block (`self._set_status("idle")` line) — but note `_set_status` now needs `state_label` to exist, so create the label first. Replace:

```python
        self.status = QLabel("●")
        self.status.setToolTip("Idle")
        self._set_status("idle")
```

with:

```python
        self.status = QLabel("●")
        self.status.setToolTip("Idle")
        self.state_label = QLabel()
        self.state_label.setObjectName("subtle")
        self._set_status("idle")
```

**3d.** In the `header` layout, add the state label right-aligned. Replace:

```python
        header.addWidget(self.local_label)
        header.addStretch()
```

with:

```python
        header.addWidget(self.local_label)
        header.addStretch()
        header.addWidget(self.state_label)
```

**3e.** Replace `_set_status` with:

```python
    def _set_status(self, state: str):
        colors = {"idle": "gray", "connect": "deepskyblue", "running": "orange",
                  "watching": "green", "retry": "#f0a24b", "error": "red"}
        tips = {"idle": "Idle", "connect": "Connecting…", "running": "Syncing…",
                "watching": "Watching for changes",
                "retry": "Connection lost — retrying",
                "error": "Last attempt failed"}
        self._state = state
        self.status.setStyleSheet(f"color: {colors[state]}; font-size: 16px;")
        self.status.setToolTip(tips[state])
        self._render_state_label()

    def _render_state_label(self):
        self.state_label.setText(state_label(
            self._state,
            pct=self._pct,
            poll=self._poll_fallback,
            retry_secs=self._retry_secs,
            last_sync=self.profile.get("last_sync"),
        ))
```

**3f.** In `_start_unison`, right before `self._set_status("connect")`, add:

```python
        self._pct = None
```

**3g.** In `_report_progress`, keep the existing body and drive the label. Replace:

```python
    def _report_progress(self, pct: int, detail: str):
        self.progress_bar.setValue(pct)
        self.progress_bar.setToolTip(detail)
        if not self.progress_bar.isVisible():
            self.progress_bar.show()
        self.main.report_progress(self, pct, detail)
```

with:

```python
    def _report_progress(self, pct: int, detail: str):
        self._pct = pct
        if self._state != "running":
            self._set_status("running")
        else:
            self._render_state_label()
        self.progress_bar.setValue(pct)
        self.progress_bar.setToolTip(detail)
        if not self.progress_bar.isVisible():
            self.progress_bar.show()
        self.main.report_progress(self, pct, detail)
```

**3h.** In `_clear_progress`, add percentage reset. Replace:

```python
    def _clear_progress(self):
        self.progress_bar.hide()
        self.progress_bar.setValue(0)
        self.main.report_progress(self, None, "")
```

with:

```python
    def _clear_progress(self):
        self._pct = None
        self.progress_bar.hide()
        self.progress_bar.setValue(0)
        self.main.report_progress(self, None, "")
```

**3i.** In `_round_ended`, record the successful round. Watch mode in the polling fallback ends a round every 30 s ("Nothing to do"), so the disk write is throttled to once a minute — the in-memory value (what the label shows) is always fresh. Add at the top of the method body (before `held, self._held_deletions = ...`):

```python
        # displayed timestamp is always fresh; disk write at most once a minute
        # (polling watch ends a round every 30 s)
        prev = self.profile.get("last_sync") or 0
        self.profile["last_sync"] = time.time()
        if self.profile["last_sync"] - prev >= 60:
            self.main.persist()
```

**3j.** In `_on_finished`, store the delay for the label. Replace:

```python
        self.main.log(f"[{self.display_name()}] watch interrupted; retrying in {delay} s…")
        self._set_status("retry")
```

with:

```python
        self.main.log(f"[{self.display_name()}] watch interrupted; retrying in {delay} s…")
        self._retry_secs = delay
        self._set_status("retry")
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_profile_row.py -v`
Expected: all PASS (old and new).

- [ ] **Step 5: Full suite, then commit**

Run: `python -m pytest tests/ -q` — expected: all pass.

```bash
git add src/unisonmaster/profile_row.py tests/test_profile_row.py
git commit -m "feat: visible state label on each card, last-sync persisted"
```

---

### Task 3: Activity line under the progress bar

**Files:**
- Modify: `src/unisonmaster/profile_row.py` (imports, new `ElidedLabel` class, `__init__`, `_handle_line`, `_report_progress`, `_clear_progress`)
- Test: `tests/test_profile_row.py` (append tests)

**Interfaces:**
- Consumes: `transfer_activity` (imported in Task 2), `self._render_state_label()` untouched.
- Produces: `ProfileRow.activity_label` (an `ElidedLabel` with `setFullText(str)` and `.full_text()`), `ProfileRow._set_activity(text: str)`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_profile_row.py`:

```python
def test_activity_hidden_by_default(row):
    assert row.activity_label.isHidden()


def test_spinner_line_shows_checking_activity(row):
    row._handle_line("\\ GammaSegmenter/RawSets/1909.jpg")
    assert not row.activity_label.isHidden()
    assert row.activity_label.full_text() == "Checking GammaSegmenter/RawSets/1909.jpg"


def test_end_line_and_progress_combine_into_activity(row):
    row._handle_line("[END] Copying img_1909.jpg")
    row._handle_line("  45% 0/1 (1 MiB of 2 MiB) 2.4 MiB/s 00:13:30 ETA")
    assert (row.activity_label.full_text()
            == "Copying img_1909.jpg · 2.4 MiB/s · ETA 00:13:30")


def test_clear_progress_hides_activity(row):
    row._handle_line("[END] Copying img_1909.jpg")
    row._clear_progress()
    assert row.activity_label.isHidden()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_profile_row.py -v`
Expected: the 4 new tests FAIL with `AttributeError: 'ProfileRow' object has no attribute 'activity_label'`; everything else passes.

- [ ] **Step 3: Implement the activity line**

In `src/unisonmaster/profile_row.py`:

**3a.** Extend the QtCore import. Replace:

```python
from PySide6.QtCore import QProcess, QTimer
```

with:

```python
from PySide6.QtCore import QProcess, Qt, QTimer
```

**3b.** Add the eliding label class right above `class ProfileRow(QFrame):`:

```python
class ElidedLabel(QLabel):
    """QLabel that middle-elides its text to the available width."""

    def __init__(self):
        super().__init__()
        self._full = ""
        self.setMinimumWidth(50)

    def setFullText(self, text: str):
        self._full = text
        self._elide()

    def full_text(self) -> str:
        return self._full

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        width = max(self.width() - 4, 50)
        self.setText(self.fontMetrics().elidedText(
            self._full, Qt.TextElideMode.ElideMiddle, width))
```

**3c.** In `__init__`, right after `self._pct: int | None = None` (from Task 2), add:

```python
        self._activity_file: str | None = None  # last per-file action line
```

**3d.** In `__init__`, right after the `self.progress_bar` block (`self.progress_bar.hide()` line), add:

```python
        self.activity_label = ElidedLabel()
        self.activity_label.setObjectName("subtle")
        self.activity_label.hide()
```

**3e.** In the card `layout`, add the activity label between the progress bar and the buttons. Replace:

```python
        layout.addWidget(self.progress_bar)
        layout.addLayout(buttons_row)
```

with:

```python
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.activity_label)
        layout.addLayout(buttons_row)
```

**3f.** Add the setter next to `_report_progress`:

```python
    def _set_activity(self, text: str):
        if text:
            self.activity_label.setFullText(text)
            self.activity_label.show()
        else:
            self.activity_label.hide()
```

**3g.** In `_handle_line`, feed the activity from spinner lines. Replace:

```python
        if _SPINNER_RE.match(s):
            return
```

with:

```python
        if _SPINNER_RE.match(s):
            self._set_activity(f"Checking {s[2:]}")
            return
```

**3h.** In `_handle_line`, remember per-file `[END]` lines. Replace the final line of the method:

```python
        self.main.log(line, raw=True)
```

with:

```python
        if s.startswith("[END] "):
            self._activity_file = s.removeprefix("[END] ")
            self._set_activity(self._activity_file)
        self.main.log(line, raw=True)
```

**3i.** In `_report_progress` (as rewritten in Task 2), add the combined activity line right after `self._pct = pct`:

```python
        self._set_activity(transfer_activity(self._activity_file, detail))
```

**3j.** In `_clear_progress` (as rewritten in Task 2), add right after `self._pct = None`:

```python
        self._activity_file = None
        self._set_activity("")
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_profile_row.py -v`
Expected: all PASS.

- [ ] **Step 5: Full suite, then commit**

Run: `python -m pytest tests/ -q` — expected: all pass.

```bash
git add src/unisonmaster/profile_row.py tests/test_profile_row.py
git commit -m "feat: per-card activity line showing current file and transfer detail"
```

---

### Task 4: Empty-state panel in the main window

**Files:**
- Modify: `src/unisonmaster/main_window.py` (`__init__`, new `_build_empty_panel`, `update_toolbar`)
- Test: `tests/test_main_window.py` (create)

**Interfaces:**
- Consumes: nothing from earlier tasks.
- Produces: `MainWindow.empty_panel: QWidget`, visibility managed by `update_toolbar()`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_main_window.py`:

```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_main_window.py -v`
Expected: FAIL with `AttributeError: 'MainWindow' object has no attribute 'empty_panel'`

- [ ] **Step 3: Implement the panel**

In `src/unisonmaster/main_window.py`:

**3a.** In `__init__`, insert the panel into the rows layout. Replace:

```python
        self.rows_layout = QVBoxLayout()
        self.rows_layout.setSpacing(8)
        self.rows_layout.setContentsMargins(4, 4, 4, 4)
        self.rows_layout.addStretch()
```

with:

```python
        self.rows_layout = QVBoxLayout()
        self.rows_layout.setSpacing(8)
        self.rows_layout.setContentsMargins(4, 4, 4, 4)
        self.rows_layout.addStretch()
        self.empty_panel = self._build_empty_panel()
        self.rows_layout.insertWidget(0, self.empty_panel, 1)
```

**3b.** Add the builder method right after `open_settings`:

```python
    def _build_empty_panel(self) -> QWidget:
        title = QLabel("No folders yet")
        title.setStyleSheet("font-size: 18px; font-weight: bold;")
        blurb = QLabel(
            "UnisonMaster keeps local folders in sync with a remote server "
            "over SSH, powered by Unison."
        )
        blurb.setObjectName("subtle")
        blurb.setWordWrap(True)
        glossary = QLabel(
            "<b>Sync</b> — one-shot two-way sync, right now<br>"
            "<b>Watch</b> — keep the pair continuously in sync<br>"
            "<b>Conflicts</b> — review files changed on both sides"
        )
        add_btn = QPushButton("Add folder")
        add_btn.setObjectName("accent")
        add_btn.clicked.connect(self.add_profile)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_row.addWidget(add_btn)
        btn_row.addStretch()

        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setSpacing(14)
        layout.addStretch()
        for w in (title, blurb, glossary):
            w.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(w)
        layout.addLayout(btn_row)
        layout.addStretch()
        return panel
```

**3c.** In `update_toolbar`, toggle the panel. Replace:

```python
    def update_toolbar(self, *_args):
        total = len(self.rows)
```

with:

```python
    def update_toolbar(self, *_args):
        total = len(self.rows)
        self.empty_panel.setVisible(total == 0)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_main_window.py -v`
Expected: 3 PASSED

- [ ] **Step 5: Full suite, manual smoke test, then commit**

Run: `python -m pytest tests/ -q` — expected: all pass.

Manual smoke test (needs a display): `./run.sh` — confirm the empty panel appears with no pairs, disappears after adding one, cards show the state label right-aligned in the header, and a sync shows the activity line.

```bash
git add src/unisonmaster/main_window.py tests/test_main_window.py
git commit -m "feat: first-run empty-state panel with Sync/Watch/Conflicts glossary"
```
