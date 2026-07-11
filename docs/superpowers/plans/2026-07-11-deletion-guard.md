# Deletion Guard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** No deletion is ever propagated automatically in either direction; held deletions are confirmed through a dialog (apply / restore / postpone), including the "replica completely emptied" abort.

**Architecture:** Syncs get `-nodeletion` on both roots (gated by a global setting). `ProfileRow` collects unison's `skipped: … (would delete …)` output lines per sync round, shows a pending badge, and auto-opens a new non-modal `DeletionsDialog` (new module `deletion_guard.py`) when new held deletions appear. Dialog actions rerun unison one-shot with `-path`/`-force`. The `confirmbigdel` abort ("completely emptied", exit 3) stops the watch and opens a recovery message box.

**Tech Stack:** Python 3.11+, PySide6 (QProcess, QDialog), pytest with the existing `qapp` fixture (`tests/conftest.py`).

**Spec:** `docs/superpowers/specs/2026-07-11-deletion-guard-design.md`

## Global Constraints

- Verified against unison 2.54.0: held-deletion line format is exactly `  skipped: <path> (would delete a file with nodeletion or nodeletionpartial set)` (one line per top-level deleted item, directories included); wipe abort message contains `has been completely emptied`; `-confirmbigdel=false` is valid CLI syntax.
- `-nodeletion <root>` arguments MUST be the exact strings returned by `unison_cmd.roots(profile)` — anything else kills unison with exit 3 ("not uniquely identifying one of the current roots").
- Setting key is `deletion_guard`, default `True`. Off must reproduce today's behaviour exactly (no extra flags, no parsing side effects visible to the user).
- Run tests with: `python -m pytest tests/ -q` (from the repo root).
- Follow existing code style: module docstring first, comments only for non-obvious constraints, `objectName`-based styling.
- ⚠ The working tree already has uncommitted changes in `src/unisonmaster/unison_cmd.py` and `tests/test_unison_cmd.py` (unrelated in-progress work). `git add` ONLY the exact paths listed in each commit step — never `git add -A`/`-u` — and if those two files show unrelated hunks, ask the user before committing them.

---

### Task 1: Setting + `-nodeletion` args builder

**Files:**
- Modify: `src/unisonmaster/config.py` (DEFAULT_SETTINGS, ~line 12)
- Modify: `src/unisonmaster/unison_cmd.py` (new function after `common_args`)
- Test: `tests/test_unison_cmd.py`

**Interfaces:**
- Consumes: `unison_cmd.roots(profile)`, `unison_cmd.load_settings()` (existing).
- Produces: `unison_cmd.deletion_guard_args(profile: dict) -> list[str]` — `["-nodeletion", <local>, "-nodeletion", <remote>]` when the `deletion_guard` setting is on, `[]` when off. `config.DEFAULT_SETTINGS["deletion_guard"] = True`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_unison_cmd.py`:

```python
def test_deletion_guard_on_by_default_covers_both_exact_roots(settings):
    # the -nodeletion argument must match a root string verbatim,
    # otherwise unison dies with "not uniquely identifying one of the
    # current roots" (exit 3)
    assert uc.deletion_guard_args(PROFILE) == [
        "-nodeletion", "/home/x/Docs",
        "-nodeletion", "ssh://dev@example:2222//srv/docs",
    ]


def test_deletion_guard_off_yields_no_flags(settings):
    settings["deletion_guard"] = False
    assert uc.deletion_guard_args(PROFILE) == []
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_unison_cmd.py -q -k deletion_guard`
Expected: 2 FAIL — `AttributeError: module 'unisonmaster.unison_cmd' has no attribute 'deletion_guard_args'` (and KeyError for the setting once the function exists).

- [ ] **Step 3: Implement**

In `src/unisonmaster/config.py`, add to `DEFAULT_SETTINGS`:

```python
DEFAULT_SETTINGS = {
    "ssh_compression": False,       # -o Compression=yes (slow links only)
    "fast_ciphers": True,           # prefer AES-GCM, keep default fallbacks
    "max_threads": 20,              # unison -maxthreads (20 = unison default)
    "large_file_resume": False,     # -copythreshold → rsync, needs rsync both sides
    "large_file_threshold_mb": 100,
    "deletion_guard": True,         # -nodeletion both roots + confirm dialog
}
```

In `src/unisonmaster/unison_cmd.py`, after `common_args`:

```python
def deletion_guard_args(profile: dict) -> list[str]:
    """-nodeletion on both roots: unison never propagates a deletion by
    itself; each held item is listed as a 'skipped: … (would delete …)'
    line and the run exits 1.  The argument must match a root string
    verbatim or unison aborts."""
    if not load_settings()["deletion_guard"]:
        return []
    args: list[str] = []
    for root in roots(profile):
        args += ["-nodeletion", root]
    return args
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_unison_cmd.py tests/test_config.py -q`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add src/unisonmaster/config.py src/unisonmaster/unison_cmd.py tests/test_unison_cmd.py
git commit -m "feat: deletion_guard setting and -nodeletion args builder"
```

---

### Task 2: Parsing, direction, and rerun-args helpers (`deletion_guard.py`, no UI yet)

**Files:**
- Create: `src/unisonmaster/deletion_guard.py`
- Create: `tests/test_deletion_guard.py`

**Interfaces:**
- Consumes: `unison_cmd.roots`, `unison_cmd.common_args`.
- Produces (all consumed by Tasks 3–5):
  - `skipped_deletion_path(line: str) -> str | None`
  - `parse_skipped_deletions(text: str) -> list[str]` (deduped, order kept)
  - `is_replica_wipe(text: str) -> bool`
  - `deletion_direction(local_root: str, rel: str) -> str` — `"remote"` (file survives locally) or `"local"`
  - `apply_deletion_args(profile, rels: list[str]) -> list[str]`
  - `restore_args(profile, direction: str, rels: list[str]) -> list[str]`
  - `wipe_recovery_args(profile, survivor_root: str) -> list[str]`
  - `wipe_delete_all_args(profile) -> list[str]`

- [ ] **Step 1: Write the failing tests**

Create `tests/test_deletion_guard.py`:

```python
"""Deletion guard: skipped-line parsing, direction, and rerun args."""

import pytest

import unisonmaster.deletion_guard as dg
import unisonmaster.unison_cmd as uc
from unisonmaster.config import DEFAULT_SETTINGS

PROFILE = {
    "name": "Docs",
    "local": "/home/x/Docs",
    "user": "dev",
    "host": "example",
    "port": 2222,
    "remote": "/srv/docs",
    "ignores": [],
}

LOCAL_ROOT = "/home/x/Docs"
REMOTE_ROOT = "ssh://dev@example:2222//srv/docs"

SAMPLE = """\
Synchronization complete at 10:54:44  (0 items transferred, 2 skipped, 0 failed)
  skipped: f1.txt (would delete a file with nodeletion or nodeletionpartial set)
  skipped: sub/dir1 (would delete a file with nodeletion or nodeletionpartial set)
  skipped: conflicted.txt (conflicting updates)
  skipped: f1.txt (would delete a file with nodeletion or nodeletionpartial set)
"""


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    current = dict(DEFAULT_SETTINGS)
    monkeypatch.setattr(uc, "load_settings", lambda: current)
    return current


def test_parse_skipped_deletions_dedupes_and_ignores_other_skip_reasons():
    assert dg.parse_skipped_deletions(SAMPLE) == ["f1.txt", "sub/dir1"]


def test_skipped_deletion_path_single_line():
    line = "  skipped: a b/c.txt (would delete a file with nodeletion or nodeletionpartial set)"
    assert dg.skipped_deletion_path(line) == "a b/c.txt"
    assert dg.skipped_deletion_path("skipped: x (conflicting updates)") is None
    assert dg.skipped_deletion_path("Propagating updates") is None


def test_is_replica_wipe():
    assert dg.is_replica_wipe(
        "The root of one of the replicas has been completely emptied.\nAborting..."
    )
    assert not dg.is_replica_wipe("Synchronization complete")


def test_deletion_direction(tmp_path):
    (tmp_path / "kept.txt").write_text("x")
    assert dg.deletion_direction(str(tmp_path), "kept.txt") == "remote"
    assert dg.deletion_direction(str(tmp_path), "gone.txt") == "local"


def test_apply_deletion_args_has_paths_and_no_nodeletion(settings):
    args = dg.apply_deletion_args(PROFILE, ["f1.txt", "sub/dir1"])
    assert args[:4] == [LOCAL_ROOT, REMOTE_ROOT, "-batch", "-auto"]
    assert "-nodeletion" not in args
    assert args.count("-path") == 2
    assert "f1.txt" in args and "sub/dir1" in args


def test_restore_args_forces_the_surviving_side(settings):
    # deleted on remote -> the local copy survives -> force local
    args = dg.restore_args(PROFILE, "remote", ["f1.txt"])
    assert args[args.index("-force") + 1] == LOCAL_ROOT
    assert args[args.index("-path") + 1] == "f1.txt"
    # deleted locally -> the remote copy survives -> force remote
    args = dg.restore_args(PROFILE, "local", ["f1.txt"])
    assert args[args.index("-force") + 1] == REMOTE_ROOT
    assert "-nodeletion" not in args


def test_wipe_recovery_args_force_survivor(settings):
    args = dg.wipe_recovery_args(PROFILE, LOCAL_ROOT)
    assert args[args.index("-force") + 1] == LOCAL_ROOT
    assert "-path" not in args and "-nodeletion" not in args


def test_wipe_delete_all_args_disables_confirmbigdel_once(settings):
    args = dg.wipe_delete_all_args(PROFILE)
    assert "-confirmbigdel=false" in args
    assert "-nodeletion" not in args
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_deletion_guard.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'unisonmaster.deletion_guard'`.

- [ ] **Step 3: Implement**

Create `src/unisonmaster/deletion_guard.py`:

```python
"""Deletion guard: parse held deletions and build the reruns that resolve them.

Syncs run with -nodeletion on both roots (see unison_cmd.deletion_guard_args),
so unison never propagates a deletion by itself; it lists each held item as
    skipped: <path> (would delete a file with nodeletion or nodeletionpartial set)
and exits 1, while everything else syncs normally.  A replica whose root was
completely emptied makes unison abort (exit 3, confirmbigdel) before planning
anything.  Verified with unison 2.54.0.
"""

import os
import re

from .unison_cmd import common_args, roots

_SKIPPED_DELETE_RE = re.compile(r"^\s*skipped: (.+) \(would delete .*\)\s*$")
_WIPE_SNIPPET = "has been completely emptied"


def skipped_deletion_path(line: str) -> str | None:
    m = _SKIPPED_DELETE_RE.match(line)
    return m.group(1) if m else None


def parse_skipped_deletions(text: str) -> list[str]:
    out: list[str] = []
    for line in text.splitlines():
        path = skipped_deletion_path(line)
        if path is not None and path not in out:
            out.append(path)
    return out


def is_replica_wipe(text: str) -> bool:
    return _WIPE_SNIPPET in text


def deletion_direction(local_root: str, rel: str) -> str:
    """Which side deleted the item: it still exists on the other one."""
    return "remote" if os.path.lexists(os.path.join(local_root, rel)) else "local"


def _base_args(profile: dict) -> list[str]:
    return roots(profile) + ["-batch", "-auto"] + common_args(profile)


def apply_deletion_args(profile: dict, rels: list[str]) -> list[str]:
    """Propagate held deletions: rerun without -nodeletion, limited to rels."""
    args = _base_args(profile)
    for rel in rels:
        args += ["-path", rel]
    return args


def restore_args(profile: dict, direction: str, rels: list[str]) -> list[str]:
    """Copy held items back from the side that still has them."""
    the_roots = roots(profile)
    force = the_roots[0] if direction == "remote" else the_roots[1]
    args = _base_args(profile) + ["-force", force]
    for rel in rels:
        args += ["-path", rel]
    return args


def wipe_recovery_args(profile: dict, survivor_root: str) -> list[str]:
    """Re-populate the emptied replica from the surviving one."""
    return _base_args(profile) + ["-force", survivor_root]


def wipe_delete_all_args(profile: dict) -> list[str]:
    """One-shot rerun that lets the whole-replica deletion through."""
    return roots(profile) + ["-batch", "-auto", "-confirmbigdel=false"] + common_args(profile)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_deletion_guard.py -q`
Expected: 8 PASS.

- [ ] **Step 5: Commit**

```bash
git add src/unisonmaster/deletion_guard.py tests/test_deletion_guard.py
git commit -m "feat: deletion-guard parsing, direction and rerun-args helpers"
```

---

### Task 3: `DeletionsDialog` (non-modal card list + sequential rerun jobs)

**Files:**
- Modify: `src/unisonmaster/deletion_guard.py` (append dialog + job helper)
- Test: `tests/test_deletion_guard.py` (append)

**Interfaces:**
- Consumes: Task 2 helpers; from `unison_cmd`: `process_env_and_sshcmd`, `cleanup_wrapper`; from the row (existing members only): `row.profile`, `row.main.log`, `row.display_name()`, `row.watch_btn`, `row.stop_watch()`, `row.start_watch()`, `row.process`.
- Produces:
  - `resolution_jobs(profile, deletions: dict[str, str], action: str, rels: list[str]) -> list[list[str]]` — `action` is `"apply"` or `"restore"`; pure, one args-list per unison run (restores grouped per direction).
  - `DeletionsDialog(row, deletions: dict[str, str])` — non-modal QDialog; caller uses `.show()`. Calls `row.deletions_handled(rels)` after successful jobs (implemented in Task 4).
  - `run_unison_job(parent, profile, main, args, on_done)` — QProcess one-shot runner reused by Task 5.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_deletion_guard.py`:

```python
def test_resolution_jobs_apply_is_one_run_without_force(settings):
    deletions = {"f1.txt": "remote", "old/": "local"}
    jobs = dg.resolution_jobs(PROFILE, deletions, "apply", ["f1.txt", "old/"])
    assert len(jobs) == 1
    assert "-force" not in jobs[0]
    assert jobs[0].count("-path") == 2


def test_resolution_jobs_restore_groups_by_direction(settings):
    deletions = {"f1.txt": "remote", "f2.txt": "remote", "g.txt": "local"}
    jobs = dg.resolution_jobs(
        PROFILE, deletions, "restore", ["f1.txt", "f2.txt", "g.txt"])
    forces = sorted(job[job.index("-force") + 1] for job in jobs)
    assert forces == sorted([LOCAL_ROOT, REMOTE_ROOT])
    remote_job = next(j for j in jobs if j[j.index("-force") + 1] == LOCAL_ROOT)
    assert remote_job.count("-path") == 2
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_deletion_guard.py -q -k resolution_jobs`
Expected: 2 FAIL — `AttributeError: … has no attribute 'resolution_jobs'`.

- [ ] **Step 3: Implement**

Append to `src/unisonmaster/deletion_guard.py` (extend the imports at the top as shown):

```python
from html import escape

from PySide6.QtCore import QProcess, Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

from .unison_cmd import cleanup_wrapper, common_args, process_env_and_sshcmd, roots
```

```python
def resolution_jobs(
    profile: dict, deletions: dict[str, str], action: str, rels: list[str]
) -> list[list[str]]:
    """Unison invocations resolving rels: one run for 'apply', one run per
    surviving side for 'restore' (-force must name a single root)."""
    if action == "apply":
        return [apply_deletion_args(profile, rels)]
    by_dir: dict[str, list[str]] = {}
    for rel in rels:
        by_dir.setdefault(deletions[rel], []).append(rel)
    return [restore_args(profile, d, rs) for d, rs in by_dir.items()]


def run_unison_job(parent, profile: dict, main, args: list[str], on_done):
    """One-shot unison QProcess with the usual env/sshcmd wrapper; logs the
    merged output and calls on_done(exit_code)."""
    env, extra, wrapper = process_env_and_sshcmd(profile)
    proc = QProcess(parent)
    proc.setProcessEnvironment(env)
    proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
    proc.readyReadStandardOutput.connect(
        lambda: main.log(
            bytes(proc.readAllStandardOutput()).decode(errors="replace"), raw=True))

    def _finished(code: int, _status):
        cleanup_wrapper(wrapper)
        proc.deleteLater()
        on_done(code)

    proc.finished.connect(_finished)
    proc.start("unison", args + extra)
    return proc


class DeletionsDialog(QDialog):
    """Held deletions: apply to the other side, restore, or postpone."""

    def __init__(self, row, deletions: dict[str, str]):
        super().__init__(row)
        self.row = row
        self.profile = row.profile
        self.main = row.main
        self.deletions = dict(deletions)      # rel -> "remote" | "local"
        self._widgets: dict[str, QFrame] = {}
        self._jobs: list[list[str]] = []
        self._job_rels: list[str] = []
        self._proc: QProcess | None = None
        self._was_watching = False
        self._buttons: list[QPushButton] = []

        self.setWindowTitle(f"Deletions pending — {row.display_name()}")
        self.resize(720, 460)

        p = self.profile
        head = QLabel(
            f"{p['local']}  ⇄  ssh://{p['user']}@{p['host']}:{p['port']}/{p['remote']}"
        )
        head.setObjectName("subtle")
        head.setWordWrap(True)

        self.info = QLabel()
        apply_all = QPushButton("Apply all deletions")
        apply_all.setObjectName("danger")
        apply_all.setToolTip("Delete these items on the surviving side too")
        apply_all.clicked.connect(lambda: self._run("apply", list(self.deletions)))
        restore_all = QPushButton("Restore all")
        restore_all.setToolTip("Copy every held item back from the side that still has it")
        restore_all.clicked.connect(lambda: self._run("restore", list(self.deletions)))
        self._buttons += [apply_all, restore_all]

        top = QHBoxLayout()
        top.addWidget(self.info)
        top.addStretch()
        top.addWidget(restore_all)
        top.addWidget(apply_all)

        self.list_layout = QVBoxLayout()
        self.list_layout.setSpacing(8)
        self.list_layout.setContentsMargins(4, 4, 4, 4)
        self.list_layout.addStretch()
        container = QWidget()
        container.setLayout(self.list_layout)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(container)

        note = QLabel(
            "Closing keeps everything as it is: unison will keep holding "
            "these deletions back on every sync."
        )
        note.setObjectName("subtle")
        note.setWordWrap(True)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(head)
        layout.addLayout(top)
        layout.addWidget(scroll)
        layout.addWidget(note)
        layout.addWidget(buttons)

        for rel in self.deletions:
            self._add_card(rel)
        self._refresh_info()

    # ---------- cards ----------

    def _add_card(self, rel: str):
        frame = QFrame()
        frame.setObjectName("card")
        direction = self.deletions[rel]
        side = "deleted on the server" if direction == "remote" else "deleted locally"
        survivor = "local copy" if direction == "remote" else "server copy"

        label = QLabel(f"<b>{escape(rel)}</b><br>"
                       f'<span style="color:#8b93a1;">{side}</span>')
        label.setWordWrap(True)

        apply_btn = QPushButton("Apply deletion")
        apply_btn.setToolTip(f"Delete the {survivor} too")
        restore_btn = QPushButton("Restore")
        restore_btn.setToolTip(f"Copy the {survivor} back to the other side")
        apply_btn.clicked.connect(lambda _=False, r=rel: self._run("apply", [r]))
        restore_btn.clicked.connect(lambda _=False, r=rel: self._run("restore", [r]))
        self._buttons += [apply_btn, restore_btn]

        hbox = QHBoxLayout(frame)
        hbox.setContentsMargins(12, 8, 12, 8)
        hbox.addWidget(label, 1)
        hbox.addWidget(restore_btn)
        hbox.addWidget(apply_btn)

        self._widgets[rel] = frame
        self.list_layout.insertWidget(self.list_layout.count() - 1, frame)

    def _refresh_info(self):
        n = len(self.deletions)
        self.info.setText(f"{n} deletion{'s' if n != 1 else ''} held back")

    def _set_buttons_enabled(self, enabled: bool):
        for btn in self._buttons:
            btn.setEnabled(enabled)

    # ---------- resolution ----------

    def _run(self, action: str, rels: list[str]):
        if self._proc or not rels:
            return
        # unison locks the replicas: pause an active watch for the rerun
        self._was_watching = self.row.watch_btn.isChecked()
        if self._was_watching or self.row.process:
            self.row.stop_watch()
        self._jobs = resolution_jobs(self.profile, self.deletions, action, rels)
        self._job_rels = list(rels)
        self._set_buttons_enabled(False)
        verb = "applying" if action == "apply" else "restoring"
        self.info.setText(f"{verb.capitalize()} {len(rels)} item(s)…")
        self.main.log(f"[{self.row.display_name()}] {verb} {len(rels)} held deletion(s).")
        self._next_job(0)

    def _next_job(self, code: int):
        if code != 0:
            self.main.log(
                f"[{self.row.display_name()}] deletion resolution failed (code {code}).")
            self._finish_run()
            return
        if not self._jobs:
            for rel in self._job_rels:
                self.deletions.pop(rel, None)
                frame = self._widgets.pop(rel, None)
                if frame:
                    self.list_layout.removeWidget(frame)
                    frame.deleteLater()
            self.row.deletions_handled(self._job_rels)
            self._finish_run()
            return
        args = self._jobs.pop(0)
        self._proc = run_unison_job(self, self.profile, self.main, args, self._job_done)

    def _job_done(self, code: int):
        self._proc = None
        self._next_job(code)

    def _finish_run(self):
        self._refresh_info()
        self._set_buttons_enabled(True)
        if self._was_watching:
            self._was_watching = False
            self.row.start_watch()
        if not self.deletions:
            self.accept()

    # ---------- lifecycle ----------

    def done(self, result: int):
        if self._proc and self._proc.state() != QProcess.ProcessState.NotRunning:
            self._proc.kill()
            self._proc.waitForFinished(1000)
        super().done(result)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_deletion_guard.py -q`
Expected: all PASS (the two new tests plus Task 2's).

- [ ] **Step 5: Commit**

```bash
git add src/unisonmaster/deletion_guard.py tests/test_deletion_guard.py
git commit -m "feat: DeletionsDialog with apply/restore reruns and job queue"
```

---

### Task 4: ProfileRow wiring — guard flags, round tracking, badge, auto-open, exit-1

**Files:**
- Modify: `src/unisonmaster/profile_row.py`
- Test: `tests/test_profile_row.py` (append)

**Interfaces:**
- Consumes: `unison_cmd.deletion_guard_args` (Task 1); `deletion_guard.skipped_deletion_path`, `deletion_guard.deletion_direction`, `deletion_guard.DeletionsDialog` (Tasks 2–3).
- Produces: `row.deletions_handled(rels: list[str])` (called by `DeletionsDialog`); `row.pending_btn` badge; `row._round_ended()` evaluated on `Synchronization complete` / `Nothing to do`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_profile_row.py`:

```python
# ---------- deletion guard ----------

SKIPPED = "  skipped: {} (would delete a file with nodeletion or nodeletionpartial set)"
ROUND_END = "Synchronization complete at 01:18:06  (0 items transferred, 2 skipped)"


def _guard_settings(monkeypatch, tmp_path, on=True):
    import unisonmaster.unison_cmd as uc
    from unisonmaster.config import DEFAULT_SETTINGS
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    current = {**DEFAULT_SETTINGS, "deletion_guard": on}
    monkeypatch.setattr(uc, "load_settings", lambda: current)
    return current


def test_unison_args_include_nodeletion_on_both_roots(row, monkeypatch, tmp_path):
    _guard_settings(monkeypatch, tmp_path)
    args = row._unison_args(watch=False)
    idx = [i for i, a in enumerate(args) if a == "-nodeletion"]
    assert [args[i + 1] for i in idx] == [
        "/tmp/does-not-matter", "ssh://dev@example:22//ws/Test"]


def test_unison_args_without_guard_when_disabled(row, monkeypatch, tmp_path):
    _guard_settings(monkeypatch, tmp_path, on=False)
    assert "-nodeletion" not in row._unison_args(watch=False)


def _feed_round(row, rels):
    for rel in rels:
        row._handle_line(SKIPPED.format(rel))
    row._handle_line(ROUND_END)


def test_held_deletions_show_badge_and_prompt_once(row, monkeypatch):
    prompts = []
    monkeypatch.setattr(row, "_open_deletions_dialog", lambda: prompts.append(1))
    _feed_round(row, ["a.txt", "b/dir"])
    assert row.pending_btn.isVisible() is False  # row itself is not shown…
    assert "2 deletions pending" in row.pending_btn.text()
    assert prompts == [1]
    # identical next round: badge stays, no second prompt
    _feed_round(row, ["a.txt", "b/dir"])
    assert prompts == [1]
    # a NEW held deletion appears: prompt again
    _feed_round(row, ["a.txt", "b/dir", "c.txt"])
    assert prompts == [1, 1]
    assert "3 deletions pending" in row.pending_btn.text()


def test_clean_round_clears_pending_state(row, monkeypatch):
    monkeypatch.setattr(row, "_open_deletions_dialog", lambda: None)
    _feed_round(row, ["a.txt"])
    assert row._pending_deletions
    row._handle_line("Nothing to do: replicas have not changed since last sync.")
    assert not row._pending_deletions
    assert not row._prompted_deletions
    assert row.pending_btn.isHidden()


def test_direction_uses_local_existence(qapp, monkeypatch, tmp_path):
    main = StubMain()
    r = ProfileRow(main, {**PROFILE, "local": str(tmp_path)})
    monkeypatch.setattr(r, "_open_deletions_dialog", lambda: None)
    (tmp_path / "kept.txt").write_text("x")
    _feed_round(r, ["kept.txt", "gone.txt"])
    assert r._pending_deletions == {("kept.txt", "remote"), ("gone.txt", "local")}
    r._retry_timer.stop()
    r.deleteLater()


def test_exit_1_with_held_deletions_is_not_a_failure(row, monkeypatch):
    monkeypatch.setattr(row, "_open_deletions_dialog", lambda: None)
    row._last_watch = False
    row.process = QProcess(row)
    _feed_round(row, ["a.txt"])
    row._on_finished(1, None)
    assert row.status.toolTip() != "Last attempt failed"


def test_exit_1_without_held_deletions_still_fails(row):
    row._last_watch = False
    row.process = QProcess(row)
    row._on_finished(1, None)
    assert row.status.toolTip() == "Last attempt failed"


def test_deletions_handled_prunes_pending(row, monkeypatch):
    monkeypatch.setattr(row, "_open_deletions_dialog", lambda: None)
    _feed_round(row, ["a.txt", "b.txt"])
    row.deletions_handled(["a.txt"])
    assert row._pending_deletions == {("b.txt", "local")}
    assert "1 deletion pending" in row.pending_btn.text()
    row.deletions_handled(["b.txt"])
    assert not row._pending_deletions
    assert row.pending_btn.isHidden()
```

Note: `row.pending_btn.isVisible()` is always False while the card itself is
never shown, so visibility asserts use `isHidden()` (explicit hide) and the
badge text instead.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_profile_row.py -q -k "nodeletion or held or direction or exit_1 or deletions_handled or clean_round"`
Expected: FAIL — `AttributeError` for `pending_btn` / `_pending_deletions` / `deletions_handled`, and missing `-nodeletion` args.

- [ ] **Step 3: Implement**

In `src/unisonmaster/profile_row.py`:

1. Extend the imports:

```python
from .deletion_guard import DeletionsDialog, deletion_direction, skipped_deletion_path
from .unison_cmd import (
    cleanup_wrapper, common_args, deletion_guard_args, process_env_and_sshcmd, roots,
)
```

2. In `__init__`, after `self._start_time = 0.0`:

```python
        # deletion guard: skipped paths seen this round / currently pending /
        # already shown to the user (auto-open only on NEW entries)
        self._held_deletions: list[str] = []
        self._pending_deletions: set[tuple[str, str]] = set()
        self._prompted_deletions: set[tuple[str, str]] = set()
        self._deletions_dlg: DeletionsDialog | None = None
```

3. In `__init__`, after `self.watch_btn` creation block, add the badge, and
   insert it in `buttons_row` right after `addStretch()`:

```python
        self.pending_btn = QPushButton()
        self.pending_btn.setObjectName("danger")
        self.pending_btn.setToolTip(
            "Deletions held back by the deletion guard — click to review")
        self.pending_btn.hide()
        self.pending_btn.clicked.connect(self._open_deletions_dialog)
```

```python
        buttons_row.addStretch()
        buttons_row.addWidget(self.pending_btn)
        for b in (self.ignores_btn, self.conflicts_btn, self.sync_btn,
                  self.watch_btn, edit_btn, del_btn):
            buttons_row.addWidget(b)
```

4. `_unison_args` gains the guard flags:

```python
    def _unison_args(self, watch: bool) -> list[str]:
        # ssh://user@host:port//abs for absolute paths; single / for home-relative
        args = (roots(self.profile)
                + ["-batch", "-auto", "-prefer", "newer"]
                + deletion_guard_args(self.profile)
                + common_args(self.profile))
        if watch:
            args += ["-repeat", "30" if self._poll_fallback else "watch"]
        return args
```

5. In `_start_unison`, reset the per-round accumulator next to
   `self._output_tail = ""`:

```python
        self._output_tail = ""
        self._line_buf = ""
        self._held_deletions = []
```

6. In `_handle_line`, right after the `if not s: return` check:

```python
        held = skipped_deletion_path(s)
        if held is not None and held not in self._held_deletions:
            self._held_deletions.append(held)
```

   and call `self._round_ended()` in BOTH round-end branches — inside the
   `"Nothing to do"` branch (before the watch-mode early return) and inside
   the `"Synchronization complete"` branch:

```python
        if "Nothing to do" in s:
            self._clear_progress()
            self._round_ended()
            if self._last_watch and self.process:
                self._set_status("watching")
                return  # idle poll round, don't repeat this every 30 s
            self.main.log(line, raw=True)
            return
        if "Synchronization complete" in s:
            self._clear_progress()
            self._round_ended()
            if self._last_watch and self.process:
                self._set_status("watching")  # poll round done, watch is live
```

7. New methods (place after `_handle_line`):

```python
    # ---------- deletion guard ----------

    def _round_ended(self):
        """Evaluate the deletions unison held back during the round that
        just finished (watch rounds and manual syncs alike)."""
        held, self._held_deletions = self._held_deletions, []
        self._pending_deletions = {
            (rel, deletion_direction(self.profile["local"], rel)) for rel in held
        }
        if not self._pending_deletions:
            self._prompted_deletions.clear()
        self._update_pending_badge()
        if self._pending_deletions - self._prompted_deletions:
            self._prompted_deletions |= self._pending_deletions
            self._open_deletions_dialog()

    def _update_pending_badge(self):
        n = len(self._pending_deletions)
        if n:
            self.pending_btn.setText(f"⚠ {n} deletion{'s' if n != 1 else ''} pending")
            self.pending_btn.show()
        else:
            self.pending_btn.hide()

    def _open_deletions_dialog(self):
        if not self._pending_deletions:
            return
        if self._deletions_dlg is not None:
            self._deletions_dlg.raise_()
            self._deletions_dlg.activateWindow()
            return
        dlg = DeletionsDialog(self, dict(self._pending_deletions))
        dlg.finished.connect(self._deletions_dialog_closed)
        self._deletions_dlg = dlg
        dlg.show()  # non-modal: the watch keeps running underneath

    def _deletions_dialog_closed(self, _result: int):
        self._deletions_dlg = None

    def deletions_handled(self, rels: list[str]):
        """Called by DeletionsDialog after a successful apply/restore run."""
        handled = set(rels)
        self._pending_deletions = {
            item for item in self._pending_deletions if item[0] not in handled
        }
        self._prompted_deletions = {
            item for item in self._prompted_deletions if item[0] not in handled
        }
        self._update_pending_badge()
```

8. In `_on_finished`, replace `self._cleanup(failed=code != 0)` with:

```python
        # exit 1 just means "some items skipped": with deletions held back
        # by the guard that is the expected, successful outcome
        held_ok = code == 1 and self._pending_deletions
        self._cleanup(failed=code != 0 and not held_ok)
```

Note for `DeletionsDialog` (Task 3): `dict(self._pending_deletions)` builds
`{rel: direction}` from the set of pairs — that is exactly the
`deletions: dict[str, str]` shape the dialog consumes.

- [ ] **Step 4: Run the full suite**

Run: `python -m pytest tests/ -q`
Expected: all PASS (including the pre-existing profile-row supervisor tests).

- [ ] **Step 5: Commit**

```bash
git add src/unisonmaster/profile_row.py tests/test_profile_row.py
git commit -m "feat: hold deletions per round, pending badge, auto-open guard dialog"
```

---

### Task 5: Whole-replica wipe — stop the watch, offer recovery

**Files:**
- Modify: `src/unisonmaster/deletion_guard.py` (append `offer_wipe_recovery`)
- Modify: `src/unisonmaster/profile_row.py` (`_on_finished`)
- Test: `tests/test_profile_row.py` (append)

**Interfaces:**
- Consumes: `deletion_guard.is_replica_wipe`, `wipe_recovery_args`, `wipe_delete_all_args`, `run_unison_job` (Tasks 2–3).
- Produces: `deletion_guard.offer_wipe_recovery(row)` — modal QMessageBox with Restore / Delete-all / Do-nothing; reruns unison one-shot.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_profile_row.py`:

```python
def test_wipe_abort_stops_watch_and_offers_recovery(row, monkeypatch):
    import unisonmaster.profile_row as pr
    offers = []
    monkeypatch.setattr(pr, "offer_wipe_recovery", lambda r: offers.append(r))
    row.watch_btn.setChecked(True)
    row._last_watch = True
    row._stopping = False
    row._start_time = time.monotonic()
    row._output_tail = (
        "The root of one of the replicas has been completely emptied.\nAborting...")
    row.process = QProcess(row)
    row._on_finished(3, None)
    assert offers == [row]
    assert not row.watch_btn.isChecked()      # watch stopped, no retry loop
    assert not row._retry_timer.isActive()


def test_wipe_abort_on_manual_sync_offers_recovery_without_watch_changes(row, monkeypatch):
    import unisonmaster.profile_row as pr
    offers = []
    monkeypatch.setattr(pr, "offer_wipe_recovery", lambda r: offers.append(r))
    row._last_watch = False
    row._output_tail = "has been completely emptied"
    row.process = QProcess(row)
    row._on_finished(3, None)
    assert offers == [row]
    assert not row._retry_timer.isActive()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_profile_row.py -q -k wipe`
Expected: FAIL — `AttributeError: module 'unisonmaster.profile_row' has no attribute 'offer_wipe_recovery'`.

- [ ] **Step 3: Implement**

Append to `src/unisonmaster/deletion_guard.py` (add `QMessageBox` to the
PySide6 widget imports):

```python
def offer_wipe_recovery(row):
    """confirmbigdel aborted the sync: one replica root was completely
    emptied.  Figure out which side survived and let the user re-populate
    the emptied one, accept the wipe, or walk away."""
    p = row.profile
    try:
        local_empty = not any(os.scandir(p["local"]))
    except OSError:
        local_empty = True
    the_roots = roots(p)
    wiped, survivor = ("local", the_roots[1]) if local_empty else ("remote", the_roots[0])

    box = QMessageBox(row)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("Replica emptied — sync aborted")
    box.setText(
        f"The <b>{wiped}</b> side of <b>{row.display_name()}</b> looks "
        "completely emptied. Unison aborted before touching anything."
    )
    box.setInformativeText(
        "This usually means the folder was deleted, a mount failed, or a "
        "container/volume was recreated. Nothing has been synced.\n\n"
        "You can copy everything back from the surviving side, accept the "
        "wipe and empty the other side too, or do nothing for now."
    )
    restore_btn = box.addButton("Restore everything", QMessageBox.ButtonRole.AcceptRole)
    delete_btn = box.addButton("Delete everything here too", QMessageBox.ButtonRole.DestructiveRole)
    box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(restore_btn)
    box.exec()
    clicked = box.clickedButton()
    if clicked is restore_btn:
        args = wipe_recovery_args(p, survivor)
        row.main.log(f"[{row.display_name()}] restoring the {wiped} replica from {survivor}.")
    elif clicked is delete_btn:
        args = wipe_delete_all_args(p)
        row.main.log(f"[{row.display_name()}] accepting the wipe: emptying the other side.")
    else:
        return

    def _done(code: int):
        ok = "finished" if code == 0 else f"failed (code {code})"
        row.main.log(f"[{row.display_name()}] wipe recovery {ok}.")

    run_unison_job(row, p, row.main, args, _done)
```

In `src/unisonmaster/profile_row.py`, extend the deletion_guard import:

```python
from .deletion_guard import (
    DeletionsDialog, deletion_direction, is_replica_wipe, offer_wipe_recovery,
    skipped_deletion_path,
)
```

and in `_on_finished`, right after the host-key block (`self._offer_hostkey_fix()` / `return`), insert:

```python
        if code != 0 and is_replica_wipe(tail):
            # retrying would abort the same way forever: stop the watch and
            # let the user decide what to do with the emptied replica
            self.watch_btn.setChecked(False)
            self._stopping = True
            offer_wipe_recovery(self)
            return
```

The wipe check happens only when
the guard setting is on? No — `confirmbigdel` is a unison default that fires
regardless of our flags, and today it silently loops the watch supervisor
against the same abort. The recovery dialog is strictly better in both modes,
so it is NOT gated on `deletion_guard`. This is a deliberate deviation from
the spec's "off = today's behaviour" line, limited to replacing a silent
infinite retry loop with a dialog; everything else stays gated.

- [ ] **Step 4: Run the full suite**

Run: `python -m pytest tests/ -q`
Expected: all PASS (the existing backoff tests still pass because their
`_output_tail` never contains the wipe snippet).

- [ ] **Step 5: Commit**

```bash
git add src/unisonmaster/deletion_guard.py src/unisonmaster/profile_row.py tests/test_profile_row.py
git commit -m "feat: replica-wipe abort stops the watch and offers recovery"
```

---

### Task 6: Settings checkbox

**Files:**
- Modify: `src/unisonmaster/dialogs.py` (`SettingsDialog`, lines ~112–179)
- Test: `tests/test_settings_dialog.py` (create)

**Interfaces:**
- Consumes: `config.DEFAULT_SETTINGS["deletion_guard"]` (Task 1).
- Produces: `SettingsDialog.settings()["deletion_guard"]` round-trips the checkbox.

- [ ] **Step 1: Write the failing test**

Create `tests/test_settings_dialog.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_settings_dialog.py -q`
Expected: FAIL — `AttributeError: 'SettingsDialog' object has no attribute 'deletion_guard_box'`.

- [ ] **Step 3: Implement**

In `SettingsDialog.__init__`, after the `threshold_spin` block:

```python
        self.deletion_guard_box = QCheckBox("Confirm deletions before propagating them")
        self.deletion_guard_box.setToolTip(
            "Holds back every deletion, in both directions, and asks in a "
            "dialog before applying it. Protects against a wiped or pruned "
            "replica being mirrored to the other side."
        )
```

after the other `setChecked` calls:

```python
        self.deletion_guard_box.setChecked(settings.get("deletion_guard", True))
```

in the form, after the threshold row:

```python
        form.addRow(self.deletion_guard_box)
```

and in `settings()`:

```python
            "deletion_guard": self.deletion_guard_box.isChecked(),
```

- [ ] **Step 4: Run the full suite**

Run: `python -m pytest tests/ -q`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add src/unisonmaster/dialogs.py tests/test_settings_dialog.py
git commit -m "feat: deletion-guard toggle in the settings dialog"
```

---

### Task 7: End-to-end smoke check against two local roots

**Files:**
- None (manual verification, no code changes).

**Interfaces:**
- Consumes: everything above.

- [ ] **Step 1: Verify held deletions end to end with real unison**

```bash
cd "$(mktemp -d)" && mkdir a b && echo hi > a/f1.txt && mkdir a/sub && echo hi > a/sub/f2.txt
unison ./a ./b -batch -auto >/dev/null 2>&1
rm -r a/sub a/f1.txt
unison ./a ./b -batch -auto -prefer newer -nodeletion ./a -nodeletion ./b; echo "exit=$?"
ls b
```

Expected: exit=1, two `skipped: … (would delete …)` lines, `b` still contains
`f1.txt` and `sub/` — matching what `parse_skipped_deletions` and
`_round_ended` consume.

- [ ] **Step 2: Launch the app and eyeball the flow**

Run: `python -m unisonmaster` (needs a display). With a test pair syncing two
folders, delete a file on one side, Sync, and confirm: badge appears, dialog
lists the file with the right direction, Restore brings it back, Apply
deletion propagates it, badge clears on the next clean sync.

- [ ] **Step 3: Final full test run**

Run: `python -m pytest tests/ -q`
Expected: all PASS.
