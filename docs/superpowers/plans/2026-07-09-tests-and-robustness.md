# Phases 0–1: Baseline Commit, Test Backfill & Watch-Supervisor Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Commit the finished ignore-packs feature as the baseline, then backfill tests for all existing pure logic (`gitignore_db.convert`, `config`, `unison_cmd`) and pin down watch-supervisor edge-case behavior with tests.

**Architecture:** No production-code restructuring. New test modules under `tests/` mirror source modules and use the existing `tests/conftest.py` (offscreen Qt + session `qapp` fixture). Module-level path constants in `config.py`/`unison_cmd.py` are isolated per-test with `monkeypatch`; network code (`GitignoreDB` class) is out of scope — only the pure `convert()` is tested.

**Tech Stack:** Python ≥ 3.10, pytest (already in `.venv`), PySide6 (QtCore only in tests), no new dependencies.

## Global Constraints

- No new dependencies (spec: "plain pytest with the existing conftest.py Qt setup. No new dependencies.")
- Tests must never touch `~/.config/UnisonMaster/` — always monkeypatch paths/env to `tmp_path`.
- Full suite must pass headless (`QT_QPA_PLATFORM=offscreen`, set by conftest) in under 1 second.
- Test command is always `.venv/bin/python -m pytest` from the repo root `/home/pmmsoares/Documents/Python/UnisonMaster`.
- Watch-supervisor changes only if a test exposes a real bug: failing test first, then the minimal fix.

---

### Task 1: Commit the ignore-packs baseline (Phase 0)

**Files:**
- Modify: none (commit-only task)
- Commit: `README.md`, `pyproject.toml`, `src/unisonmaster/profile_row.py`, `src/unisonmaster/wizard.py`, `src/unisonmaster/gitignore_db.py`, `tests/`, `docs/superpowers/specs/2026-07-06-gitignore-packs-design.md`

**Interfaces:**
- Consumes: nothing.
- Produces: a clean git baseline; all later tasks commit on top of it.

- [ ] **Step 1: Verify the working tree matches expectations**

Run: `git -C /home/pmmsoares/Documents/Python/UnisonMaster status --short`
Expected: modified `README.md`, `pyproject.toml`, `src/unisonmaster/profile_row.py`, `src/unisonmaster/wizard.py`; untracked `src/unisonmaster/gitignore_db.py`, `tests/`, `docs/superpowers/specs/2026-07-06-gitignore-packs-design.md`. If anything else is modified, stop and report — do not commit unknown changes.

- [ ] **Step 2: Run the existing suite to confirm the baseline is green**

Run: `.venv/bin/python -m pytest -q`
Expected: `12 passed`

- [ ] **Step 3: Commit**

```bash
git add README.md pyproject.toml src/unisonmaster/profile_row.py \
    src/unisonmaster/wizard.py src/unisonmaster/gitignore_db.py \
    tests/ docs/superpowers/specs/2026-07-06-gitignore-packs-design.md
git commit -m "feat: ignore packs from github/gitignore templates"
```

Expected: one commit; `git status --short` afterwards shows nothing except possibly `docs/superpowers/plans/` (this plan).

---

### Task 2: Tests for `gitignore_db.convert()`

**Files:**
- Create: `tests/test_gitignore_db.py`
- Modify: none (`src/unisonmaster/gitignore_db.py` only if a test exposes a bug)

**Interfaces:**
- Consumes: `unisonmaster.gitignore_db.convert(text: str) -> tuple[list[str], int, int]` — returns `(patterns, skipped_negations, skipped_unsupported)`; patterns are strings like `"Name x"` / `"Path a/b"`.
- Produces: nothing used by later tasks.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_gitignore_db.py` with exactly this content. The table cases come straight from the conversion table in `docs/superpowers/specs/2026-07-06-gitignore-packs-design.md`.

```python
"""Table-driven tests for the gitignore -> Unison ignore converter."""

import pytest

from unisonmaster.gitignore_db import convert


# (gitignore line, expected patterns, negations, unsupported)
CASES = [
    # blank / comment: dropped silently
    ("", [], 0, 0),
    ("   ", [], 0, 0),
    ("# a comment", [], 0, 0),
    # negation: skipped, counted
    ("!keep.me", [], 1, 0),
    # dir-only trailing slash: stripped
    ("build/", ["Name build"], 0, 0),
    ("docs/build/", ["Path docs/build"], 0, 0),
    # **/x single segment -> Name
    ("**/node_modules", ["Name node_modules"], 0, 0),
    # x/** -> Path (contents of a dir: ignore the dir)
    ("dist/**", ["Path dist"], 0, 0),
    # no slash -> Name, unison globs pass through
    ("*.py[cod]", ["Name *.py[cod]"], 0, 0),
    ("?emp", ["Name ?emp"], 0, 0),
    # anchored (leading slash stripped) -> Path
    ("/coverage.xml", ["Path coverage.xml"], 0, 0),
    ("a/b.txt", ["Path a/b.txt"], 0, 0),
    # leftover ** not expressible -> unsupported
    ("a/**/b", [], 0, 1),
    ("**/logs/debug.log", [], 0, 1),
    # escapes unescaped to the literal
    ("\\#literal", ["Name #literal"], 0, 0),
    ("\\!literal", ["Name !literal"], 0, 0),
    # a bare slash reduces to nothing: dropped
    ("/", [], 0, 0),
]


@pytest.mark.parametrize("line,patterns,negations,unsupported", CASES)
def test_single_line(line, patterns, negations, unsupported):
    assert convert(line) == (patterns, negations, unsupported)


def test_duplicates_dropped_order_preserved():
    text = "b.log\na.log\nb.log\n**/a.log\n"
    patterns, negations, unsupported = convert(text)
    assert patterns == ["Name b.log", "Name a.log"]
    assert (negations, unsupported) == (0, 0)


def test_realistic_template_mix():
    text = (
        "# Byte-compiled files\n"
        "__pycache__/\n"
        "*.py[cod]\n"
        "\n"
        "!important.pyc\n"
        "build/**/tmp\n"
        "/dist/\n"
    )
    patterns, negations, unsupported = convert(text)
    assert patterns == ["Name __pycache__", "Name *.py[cod]", "Path dist"]
    assert negations == 1
    assert unsupported == 1
```

- [ ] **Step 2: Run to verify the new tests run (and see whether any fail)**

Run: `.venv/bin/python -m pytest tests/test_gitignore_db.py -v`
Expected: all pass — `convert()` is already implemented. **If a test fails**, first re-check the expectation against the spec's conversion table; if the code disagrees with the spec, fix `convert()` minimally and re-run. Do not weaken a test to match buggy code.

- [ ] **Step 3: Run the full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: `31 passed` (12 existing + 19 new)

- [ ] **Step 4: Commit**

```bash
git add tests/test_gitignore_db.py
git commit -m "test: table-driven coverage for gitignore convert()"
```

---

### Task 3: Tests for `config.py` persistence

**Files:**
- Create: `tests/test_config.py`
- Modify: none (`src/unisonmaster/config.py` only if a test exposes a bug)

**Interfaces:**
- Consumes: `unisonmaster.config` — `load_profiles() -> list[dict]`, `save_profiles(list[dict])`, `load_settings() -> dict`, `save_settings(dict)`, module constants `CONFIG_DIR`, `CONFIG_FILE`, `SETTINGS_FILE`, `DEFAULT_SETTINGS`.
- Produces: the `cfg` fixture pattern (monkeypatched module constants) reused conceptually by Task 4.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_config.py` with exactly this content. `config.py` reads the module-level constants at call time, so monkeypatching them redirects everything to `tmp_path`:

```python
"""Profile/settings persistence: round-trips, permissions, defaults."""

import json
import stat

import pytest

import unisonmaster.config as config


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "profiles.json")
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings.json")
    return config


PROFILE = {
    "name": "Docs",
    "local": "/home/x/Docs",
    "user": "dev",
    "host": "example",
    "port": 2222,
    "remote": "/srv/docs",
    "ignores": ["Name *.tmp"],
}


def test_profiles_round_trip(cfg):
    cfg.save_profiles([PROFILE])
    assert cfg.load_profiles() == [PROFILE]


def test_profiles_file_is_private(cfg):
    cfg.save_profiles([PROFILE])
    mode = stat.S_IMODE(cfg.CONFIG_FILE.stat().st_mode)
    assert mode == 0o600  # may contain passwords


def test_load_profiles_missing_file_returns_empty(cfg):
    assert cfg.load_profiles() == []


def test_load_profiles_corrupt_json_returns_empty(cfg):
    cfg.CONFIG_FILE.write_text("{not json")
    assert cfg.load_profiles() == []


def test_settings_defaults_when_file_absent(cfg):
    assert cfg.load_settings() == cfg.DEFAULT_SETTINGS


def test_settings_partial_file_merged_over_defaults(cfg):
    cfg.SETTINGS_FILE.write_text(json.dumps({"ssh_compression": True}))
    loaded = cfg.load_settings()
    assert loaded["ssh_compression"] is True
    assert loaded["max_threads"] == cfg.DEFAULT_SETTINGS["max_threads"]


def test_settings_round_trip(cfg):
    settings = {**cfg.DEFAULT_SETTINGS, "max_threads": 5}
    cfg.save_settings(settings)
    assert cfg.load_settings() == settings


def test_settings_corrupt_json_falls_back_to_defaults(cfg):
    cfg.SETTINGS_FILE.write_text("][")
    assert cfg.load_settings() == cfg.DEFAULT_SETTINGS


def test_settings_unknown_keys_are_tolerated(cfg):
    # a file written by a newer version must not break loading
    cfg.SETTINGS_FILE.write_text(json.dumps({"future_option": 1}))
    loaded = cfg.load_settings()
    assert loaded["future_option"] == 1
    assert loaded["fast_ciphers"] is True
```

- [ ] **Step 2: Run the new tests**

Run: `.venv/bin/python -m pytest tests/test_config.py -v`
Expected: 9 passed. Same rule as Task 2 if anything fails: check expectation against the code's documented intent, fix the code only for real bugs.

- [ ] **Step 3: Run the full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: `40 passed`

- [ ] **Step 4: Commit**

```bash
git add tests/test_config.py
git commit -m "test: config persistence round-trips, permissions, defaults"
```

---

### Task 4: Tests for `unison_cmd.py` builders

**Files:**
- Create: `tests/test_unison_cmd.py`
- Modify: none (`src/unisonmaster/unison_cmd.py` only if a test exposes a bug)

**Interfaces:**
- Consumes: `unisonmaster.unison_cmd` — `roots(profile) -> list[str]`, `common_args(profile) -> list[str]`, `process_env_and_sshcmd(profile) -> (QProcessEnvironment, extra_args, wrapper_path)`, `cleanup_wrapper(path)`. Note `unison_cmd` does `from .config import ... load_settings` at import time, so the patch target is `unisonmaster.unison_cmd.load_settings` (NOT `unisonmaster.config.load_settings`).
- Produces: nothing used by later tasks.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_unison_cmd.py` with exactly this content:

```python
"""Unison/ssh command builders: flags, settings toggles, sshpass handling."""

import os
import stat as stat_mod
from pathlib import Path

import pytest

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


@pytest.fixture
def settings(tmp_path, monkeypatch):
    """Controllable settings dict + ControlMaster sockets under tmp_path."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    current = dict(DEFAULT_SETTINGS)
    monkeypatch.setattr(uc, "load_settings", lambda: current)
    return current


def sshargs(args: list[str]) -> str:
    return args[args.index("-sshargs") + 1]


def test_roots(settings):
    assert uc.roots(PROFILE) == [
        "/home/x/Docs",
        "ssh://dev@example:2222//srv/docs",
    ]


def test_common_args_always_present_options(settings):
    args = uc.common_args(PROFILE)
    assert args[0] == "-times"
    opts = sshargs(args)
    assert "-o StrictHostKeyChecking=accept-new" in opts
    assert "-o ControlMaster=auto" in opts
    assert "-o ControlPersist=600" in opts
    assert "-o ServerAliveInterval=10" in opts
    assert "-o ServerAliveCountMax=3" in opts


def test_control_path_has_no_spaces(settings):
    # unison splits -sshargs on whitespace: a socket path with a space breaks it
    opts = sshargs(uc.common_args(PROFILE))
    control = [o for o in opts.split(" -o ") if "ControlPath" in o]
    assert control and " " not in control[0]


def test_fast_ciphers_toggle(settings):
    assert "-o Ciphers=^aes128-gcm" in sshargs(uc.common_args(PROFILE))
    settings["fast_ciphers"] = False
    assert "Ciphers" not in sshargs(uc.common_args(PROFILE))


def test_compression_toggle(settings):
    assert "Compression" not in sshargs(uc.common_args(PROFILE))
    settings["ssh_compression"] = True
    assert "-o Compression=yes" in sshargs(uc.common_args(PROFILE))


def test_maxthreads_from_settings(settings):
    settings["max_threads"] = 7
    args = uc.common_args(PROFILE)
    assert args[args.index("-maxthreads") + 1] == "7"


def test_copythreshold_only_with_large_file_resume(settings):
    assert "-copythreshold" not in uc.common_args(PROFILE)
    settings["large_file_resume"] = True
    settings["large_file_threshold_mb"] = 100
    args = uc.common_args(PROFILE)
    assert args[args.index("-copythreshold") + 1] == "102400"  # MB -> KB


def test_servercmd_only_when_set(settings):
    assert "-servercmd" not in uc.common_args(PROFILE)
    args = uc.common_args({**PROFILE, "servercmd": "/opt/bin/unison"})
    assert args[args.index("-servercmd") + 1] == "/opt/bin/unison"


def test_ignore_flag_per_pattern(settings):
    profile = {**PROFILE, "ignores": ["Name *.tmp", "Path build"]}
    args = uc.common_args(profile)
    assert args.count("-ignore") == 2
    assert "Name *.tmp" in args and "Path build" in args


def test_no_password_means_no_wrapper(settings):
    env, extra, wrapper = uc.process_env_and_sshcmd(PROFILE)
    assert extra == [] and wrapper is None
    assert not env.contains("SSHPASS")


def test_password_goes_through_sshpass_env_never_argv(settings):
    profile = {**PROFILE, "password": "s3cret"}
    env, extra, wrapper = uc.process_env_and_sshcmd(profile)
    try:
        assert env.value("SSHPASS") == "s3cret"
        assert extra == ["-sshcmd", wrapper]
        assert "s3cret" not in " ".join(extra)
        content = Path(wrapper).read_text()
        assert "sshpass -e ssh" in content
        mode = stat_mod.S_IMODE(os.stat(wrapper).st_mode)
        assert mode & stat_mod.S_IXUSR  # wrapper must be executable
    finally:
        uc.cleanup_wrapper(wrapper)
    assert not Path(wrapper).exists()


def test_cleanup_wrapper_tolerates_none_and_missing(settings):
    uc.cleanup_wrapper(None)
    uc.cleanup_wrapper("/nonexistent/wrapper.sh")  # must not raise
```

- [ ] **Step 2: Run the new tests**

Run: `.venv/bin/python -m pytest tests/test_unison_cmd.py -v`
Expected: 12 passed. Same fix-the-code-not-the-test rule as before.

- [ ] **Step 3: Run the full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: `52 passed`

- [ ] **Step 4: Commit**

```bash
git add tests/test_unison_cmd.py
git commit -m "test: unison/ssh command builders and sshpass handling"
```

---

### Task 5: Watch-supervisor edge-case tests (backoff + fsmonitor fallback)

**Files:**
- Modify: `tests/test_profile_row.py` (append new tests; keep everything existing)
- Modify: `src/unisonmaster/profile_row.py` only if a test exposes a real bug

**Interfaces:**
- Consumes: `ProfileRow` internals exercised by the existing tests in `tests/test_profile_row.py`: `_on_finished(code, status)`, `_retry_timer` (QTimer, `.interval()` in ms), `_restart_delay`, `_start_time`, `_output_tail`, `_poll_fallback`, `_unison_args(watch) -> list[str]`, plus the module's `StubMain`, `PROFILE`, `row` fixture and `_fail_watch_process(row)` helper (which sets `_start_time = time.monotonic()`, so a simulated failure always counts as a *fast* failure, `ran < 120`).
- Produces: nothing used by later tasks.

- [ ] **Step 1: Append the new tests**

Append to `tests/test_profile_row.py`:

```python
# ---------- backoff & fsmonitor fallback ----------


def test_backoff_doubles_and_caps_at_60(row):
    delays = []
    for _ in range(6):
        _fail_watch_process(row)          # fast failure (ran < 120 s)
        delays.append(row._retry_timer.interval() // 1000)
        row._retry_timer.stop()
    assert delays == [5, 10, 20, 40, 60, 60]


def test_backoff_resets_after_healthy_run(row):
    for _ in range(3):
        _fail_watch_process(row)          # escalate the backoff to 40 s
        row._retry_timer.stop()
    row.watch_btn.setChecked(True)
    row._last_watch = True
    row._stopping = False
    row._start_time = time.monotonic() - 300   # ran > 120 s: healthy run
    row.process = QProcess(row)
    row._on_finished(1, None)
    assert row._retry_timer.interval() == 5000  # back to the 5 s floor
    assert row._restart_delay == 5
    row._retry_timer.stop()


def test_fsmonitor_fallback_restarts_immediately_in_poll_mode(row):
    starts = []
    row._start_unison = lambda watch: starts.append(watch)
    row.watch_btn.setChecked(True)
    row._last_watch = True
    row._stopping = False
    row._start_time = time.monotonic()
    row._output_tail = "Fatal error: No file monitoring helper program found"
    row.process = QProcess(row)
    row._on_finished(3, None)
    assert row._poll_fallback is True
    assert starts == [True]               # instant restart, no backoff wait
    assert not row._retry_timer.isActive()


def test_fsmonitor_fallback_triggers_only_once(row):
    starts = []
    row._start_unison = lambda watch: starts.append(watch)
    row._poll_fallback = True             # fallback already engaged
    row.watch_btn.setChecked(True)
    row._last_watch = True
    row._stopping = False
    row._start_time = time.monotonic()
    row._output_tail = "Fatal error: No file monitoring helper program found"
    row.process = QProcess(row)
    row._on_finished(3, None)
    assert starts == []                   # second time: normal retry path
    assert row._retry_timer.isActive()
    row._retry_timer.stop()


def test_poll_fallback_switches_repeat_flag(row, monkeypatch, tmp_path):
    import unisonmaster.unison_cmd as uc
    from unisonmaster.config import DEFAULT_SETTINGS

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(uc, "load_settings", lambda: dict(DEFAULT_SETTINGS))
    row._poll_fallback = False
    assert row._unison_args(watch=True)[-2:] == ["-repeat", "watch"]
    row._poll_fallback = True
    assert row._unison_args(watch=True)[-2:] == ["-repeat", "30"]
    assert "-repeat" not in row._unison_args(watch=False)
```

- [ ] **Step 2: Run the new tests**

Run: `.venv/bin/python -m pytest tests/test_profile_row.py -v`
Expected: 17 passed (12 existing + 5 new). If a supervisor test fails, the expectation encodes the spec — treat it as a real bug in `profile_row.py`, fix minimally, and re-run.

- [ ] **Step 3: Run the full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: `57 passed`

- [ ] **Step 4: Commit**

```bash
git add tests/test_profile_row.py src/unisonmaster/profile_row.py
git commit -m "test: watch-supervisor backoff and fsmonitor-fallback edge cases"
```

(Include `profile_row.py` in the add only if a fix was needed; otherwise add just the test file.)

---

### Task 6: Document how to run the tests

**Files:**
- Modify: `README.md` (the `## Development` section, around line 107)

**Interfaces:**
- Consumes: nothing.
- Produces: nothing — documentation only.

- [ ] **Step 1: Add the test command to the Development section**

In `README.md`, change:

```markdown
## Development

```bash
.venv/bin/pip install -e .        # editable install
.venv/bin/python -m unisonmaster  # run from source
```
```

to:

```markdown
## Development

```bash
.venv/bin/pip install -e .        # editable install
.venv/bin/python -m unisonmaster  # run from source
.venv/bin/python -m pytest        # run the test suite (headless)
```
```

- [ ] **Step 2: Run the full suite one last time**

Run: `.venv/bin/python -m pytest -q`
Expected: `57 passed` in < 1 s

- [ ] **Step 3: Commit**

```bash
git add README.md
git commit -m "docs: mention the test suite in the Development section"
```
