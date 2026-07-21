# UI Pass and Feature Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Harden three existing edge cases (corrupt profiles file, leaked temp wrappers, an SSH call that skips the shared master) and polish four UI surfaces (tooltips, minimum window size, log coloring, app icon) without adding features.

**Architecture:** Small, self-contained changes to existing modules. Each hardening item extracts/adjusts a pure function so it can be unit-tested, then wires it into the one call site. UI polish edits `main_window.py`, `config.py`, and `app.py`. No new dependencies, no new modules.

**Tech Stack:** Python 3.10+, PySide6, pytest (headless via `QT_QPA_PLATFORM=offscreen` in `tests/conftest.py`).

## Global Constraints

- No new runtime dependencies; PySide6 + stdlib only.
- Full suite runs headless and must stay green: `python -m pytest -q`.
- `profiles.json` may contain passwords — never widen its `0o600` mode; never rewrite it on load.
- Follow existing style: pure logic as module-level functions in the same file, tested in the mirroring `tests/test_<module>.py`.
- Commit after each task with the `Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>` trailer.

---

## File map

- `src/unisonmaster/config.py` — add profile-shape validation + skipped-count accessor (H1); add app-icon asset (P3).
- `src/unisonmaster/main_window.py` — log skipped profiles (H1); token-based log coloring (P2); toolbar tooltips + minimum size (P1).
- `src/unisonmaster/unison_cmd.py` — `ssh_base_options()` shared list + `sweep_stale_wrappers()` (H2, H3).
- `src/unisonmaster/conflicts.py` — remote `stat` uses `ssh_base_options()` (H3).
- `src/unisonmaster/app.py` — call the sweep and set the window icon (H2, P3).
- Tests: `tests/test_config.py`, `tests/test_unison_cmd.py`, `tests/test_main_window.py`.

---

### Task 1: Harden profile loading (H1)

**Files:**
- Modify: `src/unisonmaster/config.py`
- Modify: `src/unisonmaster/main_window.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces: `config.REQUIRED_PROFILE_KEYS: tuple[str, ...]`, `config.load_profiles() -> list[dict]` (now returns only well-formed dicts), `config.skipped_profiles() -> int` (count dropped by the most recent `load_profiles()` call).
- Consumes: nothing from other tasks.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_config.py`:

```python
def test_load_profiles_rejects_non_list(cfg):
    cfg.CONFIG_FILE.write_text(json.dumps({"local": "/x"}))
    assert cfg.load_profiles() == []


def test_load_profiles_drops_non_dict_entries(cfg):
    cfg.CONFIG_FILE.write_text(json.dumps([PROFILE, "garbage", 42]))
    assert cfg.load_profiles() == [PROFILE]
    assert cfg.skipped_profiles() == 2


def test_load_profiles_drops_entries_missing_required_keys(cfg):
    cfg.CONFIG_FILE.write_text(json.dumps([PROFILE, {"name": "no roots"}]))
    assert cfg.load_profiles() == [PROFILE]
    assert cfg.skipped_profiles() == 1


def test_load_profiles_valid_round_trip_reports_zero_skips(cfg):
    cfg.save_profiles([PROFILE])
    assert cfg.load_profiles() == [PROFILE]
    assert cfg.skipped_profiles() == 0
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_config.py -k load_profiles -v`
Expected: FAIL — `AttributeError: module 'unisonmaster.config' has no attribute 'skipped_profiles'`.

- [ ] **Step 3: Implement the validation in `config.py`**

Add the constant and module state near the top (after `DEFAULT_SETTINGS`):

```python
# a profile is usable only if it carries the roots ProfileRow dereferences
REQUIRED_PROFILE_KEYS = ("local", "host", "user", "port", "remote")

_last_skipped = 0
```

Replace `load_profiles()` with:

```python
def load_profiles() -> list[dict]:
    """Return only well-formed profiles; count and drop malformed ones so a
    corrupt or hand-edited profiles.json can never crash startup. The file is
    left untouched — a bad transient edit is not destroyed."""
    global _last_skipped
    _last_skipped = 0
    try:
        data = json.loads(CONFIG_FILE.read_text())
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    valid: list[dict] = []
    for entry in data:
        if isinstance(entry, dict) and all(k in entry for k in REQUIRED_PROFILE_KEYS):
            valid.append(entry)
        else:
            _last_skipped += 1
    return valid


def skipped_profiles() -> int:
    """How many entries the most recent load_profiles() dropped as malformed."""
    return _last_skipped
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest tests/test_config.py -k load_profiles -v`
Expected: PASS (4 tests).

- [ ] **Step 5: Wire the skipped-count into the log**

In `src/unisonmaster/main_window.py`, extend the config import:

```python
from .config import (
    load_profiles, load_settings, save_profiles, save_settings, skipped_profiles,
)
```

At the very end of `MainWindow.__init__` (after `self.update_toolbar()`), add:

```python
        skipped = skipped_profiles()
        if skipped:
            self.log(
                f"Skipped {skipped} invalid saved profile"
                f"{'s' if skipped != 1 else ''} in profiles.json."
            )
```

- [ ] **Step 6: Run the full suite**

Run: `python -m pytest -q`
Expected: PASS (existing 134 + 4 new).

- [ ] **Step 7: Commit**

```bash
git add src/unisonmaster/config.py src/unisonmaster/main_window.py tests/test_config.py
git commit -m "fix: validate profiles.json shape on load, skip malformed entries

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

### Task 2: Sweep stale SSH wrapper temp files (H2)

**Files:**
- Modify: `src/unisonmaster/unison_cmd.py`
- Modify: `src/unisonmaster/app.py`
- Test: `tests/test_unison_cmd.py`

**Interfaces:**
- Produces: `unison_cmd.sweep_stale_wrappers() -> None` — unlinks `unison_ssh_*.sh` in the system temp dir; never raises.
- Consumes: nothing from other tasks.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_unison_cmd.py` (note `import glob` is not needed in the test; use `tmp_path`):

```python
def test_sweep_stale_wrappers_removes_only_wrappers(tmp_path, monkeypatch):
    monkeypatch.setattr(uc.tempfile, "gettempdir", lambda: str(tmp_path))
    (tmp_path / "unison_ssh_abc.sh").write_text("#!/bin/sh\n")
    (tmp_path / "unison_ssh_def.sh").write_text("#!/bin/sh\n")
    keep = tmp_path / "important.txt"
    keep.write_text("data")
    uc.sweep_stale_wrappers()
    assert not (tmp_path / "unison_ssh_abc.sh").exists()
    assert not (tmp_path / "unison_ssh_def.sh").exists()
    assert keep.exists()


def test_sweep_stale_wrappers_never_raises_on_missing_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(uc.tempfile, "gettempdir", lambda: str(tmp_path / "missing"))
    uc.sweep_stale_wrappers()  # must not raise
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_unison_cmd.py -k sweep -v`
Expected: FAIL — `AttributeError: module 'unisonmaster.unison_cmd' has no attribute 'sweep_stale_wrappers'`.

- [ ] **Step 3: Implement the sweep in `unison_cmd.py`**

Add `import glob` to the imports at the top, then add near `cleanup_wrapper`:

```python
def sweep_stale_wrappers() -> None:
    """Remove -sshcmd wrapper scripts left in the temp dir by a crashed run.
    Only files matching unison's own 'unison_ssh_*.sh' prefix are touched;
    assumes a single running instance. Never raises."""
    pattern = os.path.join(tempfile.gettempdir(), "unison_ssh_*.sh")
    for path in glob.glob(pattern):
        try:
            os.unlink(path)
        except OSError:
            pass
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest tests/test_unison_cmd.py -k sweep -v`
Expected: PASS (2 tests).

- [ ] **Step 5: Call the sweep at startup**

In `src/unisonmaster/app.py`, add the import and the call:

```python
from .config import ensure_assets
from .main_window import MainWindow
from .style import build_style
from .unison_cmd import sweep_stale_wrappers
```

Inside `main()`, after `ensure_assets()`:

```python
    ensure_assets()
    sweep_stale_wrappers()
```

- [ ] **Step 6: Run the full suite**

Run: `python -m pytest -q`
Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add src/unisonmaster/unison_cmd.py src/unisonmaster/app.py tests/test_unison_cmd.py
git commit -m "fix: sweep leaked unison_ssh_*.sh wrappers at startup

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

### Task 3: Share the SSH master options with the conflicts stat (H3)

**Files:**
- Modify: `src/unisonmaster/unison_cmd.py`
- Modify: `src/unisonmaster/conflicts.py`
- Test: `tests/test_unison_cmd.py`

**Interfaces:**
- Produces: `unison_cmd.ssh_base_options(settings: dict) -> list[str]` — the shared `-o` tokens as a flat argv list. `unison_cmd._ssh_options(settings)` now equals `" ".join(ssh_base_options(settings))`.
- Consumes: nothing from other tasks. `conflicts._fetch_remote_times` consumes `ssh_base_options` and `config.load_settings`.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_unison_cmd.py`:

```python
def test_ssh_base_options_has_shared_master_opts(settings):
    opts = uc.ssh_base_options(settings)
    assert "ControlMaster=auto" in opts
    assert any(o.startswith("ControlPath=") for o in opts)
    assert "ControlPersist=600" in opts
    assert "ServerAliveInterval=10" in opts
    assert "ServerAliveCountMax=3" in opts
    assert "StrictHostKeyChecking=accept-new" in opts


def test_ssh_base_options_honors_cipher_and_compression_toggles(settings):
    settings["fast_ciphers"] = False
    settings["ssh_compression"] = True
    opts = uc.ssh_base_options(settings)
    assert not any(o.startswith("Ciphers=") for o in opts)
    assert "Compression=yes" in opts


def test_ssh_options_string_matches_base_list(settings):
    assert uc._ssh_options(settings) == " ".join(uc.ssh_base_options(settings))
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_unison_cmd.py -k ssh_base -v`
Expected: FAIL — `AttributeError: ... has no attribute 'ssh_base_options'`.

- [ ] **Step 3: Extract `ssh_base_options` and rebuild `_ssh_options` on it**

In `src/unisonmaster/unison_cmd.py`, replace the existing `_ssh_options` function with:

```python
def ssh_base_options(settings: dict) -> list[str]:
    """The shared ssh -o options as a flat argv list, reused verbatim by the
    unison -sshargs string and by direct ssh calls (conflicts stat), so the
    two can never drift. Control sockets are shared per host: restarts,
    conflict scans and repeated syncs skip the SSH handshake (and password)."""
    opts = [
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ControlMaster=auto",
        "-o", f"ControlPath={_control_dir()}/um-%C",
        "-o", "ControlPersist=600",
        # detect dead connections in ~30 s so the watch supervisor restarts
        "-o", "ServerAliveInterval=10",
        "-o", "ServerAliveCountMax=3",
    ]
    if settings["fast_ciphers"]:
        opts += ["-o", f"Ciphers={_FAST_CIPHERS}"]
    if settings["ssh_compression"]:
        opts += ["-o", "Compression=yes"]
    return opts


def _ssh_options(settings: dict) -> str:
    """The same options as one whitespace-joined string for unison -sshargs
    (unison re-splits it on whitespace, so the socket path must be space-free)."""
    return " ".join(ssh_base_options(settings))
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest tests/test_unison_cmd.py -k "ssh_base or common_args or control_path" -v`
Expected: PASS — the three new tests plus the existing `_sshargs`/ControlPath tests still green (the joined string is byte-identical to before).

- [ ] **Step 5: Route the conflicts remote stat through the shared options**

In `src/unisonmaster/conflicts.py`, update the imports:

```python
from .config import load_settings
from .unison_cmd import (
    cleanup_wrapper, common_args, process_env_and_sshcmd, roots, ssh_base_options,
)
```

In `_fetch_remote_times`, replace the `args = [...]` assignment:

```python
        args = (["-p", str(p["port"])] + ssh_base_options(load_settings())
                + [f"{p['user']}@{p['host']}", cmd])
```

(Leave the `program = wrapper or "ssh"`, env, and `proc.start(program, args)` lines unchanged.)

- [ ] **Step 6: Run the full suite**

Run: `python -m pytest -q`
Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add src/unisonmaster/unison_cmd.py src/unisonmaster/conflicts.py tests/test_unison_cmd.py
git commit -m "fix: conflicts remote stat reuses the shared SSH master

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

### Task 4: Token-based log coloring (P2)

**Files:**
- Modify: `src/unisonmaster/main_window.py`
- Test: `tests/test_main_window.py`

**Interfaces:**
- Produces: `MainWindow._line_color(line: str) -> str` (unchanged signature; keyword matching is now token-based). Colors: command `#7ec8ff`, error `#ff6b6b`, warning `#f0a24b`, success `#6fcf7f`, default `#c8d0da`.
- Consumes: nothing from other tasks.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_main_window.py`:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_main_window.py -k line_color -v`
Expected: FAIL — `test_line_color_file_named_error_is_not_red` fails (currently returns `#ff6b6b`).

- [ ] **Step 3: Replace the substring matching with token matching**

In `src/unisonmaster/main_window.py`, add module-level constants below `PROGRESS_CYCLE_MS`:

```python
# log line coloring: a keyword colors a line only as a standalone token
# (after stripping surrounding punctuation), so path tokens like "error.log"
# are not miscolored. Success phrases stay substring matches (multi-word).
_ERROR_WORDS = frozenset({"error", "fatal", "failed", "refused"})
_WARN_WORDS = frozenset({"warning", "interrupted", "skipped", "retrying"})
_SUCCESS_SNIPPETS = ("(code 0)", "synchronization complete",
                     "nothing to do", "removed from known_hosts")
_TOKEN_STRIP = ":.,;!()[]"
```

Replace the `_line_color` static method body with:

```python
    @staticmethod
    def _line_color(line: str) -> str:
        if line.startswith("$"):
            return "#7ec8ff"
        words = {tok.strip(_TOKEN_STRIP).lower() for tok in line.split()}
        if words & _ERROR_WORDS:
            return "#ff6b6b"
        if words & _WARN_WORDS:
            return "#f0a24b"
        if any(s in line.lower() for s in _SUCCESS_SNIPPETS):
            return "#6fcf7f"
        return "#c8d0da"
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest tests/test_main_window.py -k line_color -v`
Expected: PASS (6 tests).

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest -q`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/unisonmaster/main_window.py tests/test_main_window.py
git commit -m "fix: color log lines by whole-token match so filenames aren't miscolored

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

### Task 5: Toolbar tooltips and minimum window size (P1)

**Files:**
- Modify: `src/unisonmaster/main_window.py`
- Test: `tests/test_main_window.py`

**Interfaces:**
- Consumes: nothing. Produces: no new API — `MainWindow` now sets a minimum size and toolbar tooltips.

- [ ] **Step 1: Write the failing test**

Add to `tests/test_main_window.py`:

```python
def test_main_window_has_minimum_size(window):
    assert window.minimumWidth() >= 640
    assert window.minimumHeight() >= 420
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest tests/test_main_window.py -k minimum_size -v`
Expected: FAIL — `minimumWidth()` is `0`.

- [ ] **Step 3: Add the minimum size and tooltips**

In `src/unisonmaster/main_window.py`, `MainWindow.__init__`, immediately after `self.resize(900, 560)`:

```python
        self.setMinimumSize(640, 420)
```

Add tooltips to the toolbar buttons where they are created (each on the line after its `QPushButton(...)`):

```python
        add_btn.setToolTip("Add a new local ⇄ remote folder pair")
        settings_btn.setToolTip("Global transfer settings (applied on the next sync/watch)")
        self.select_btn.setToolTip("Select or deselect every folder pair")
        self.sync_batch_btn.setToolTip("Sync the selected pairs, or all pairs if none are selected")
        self.watch_batch_btn.setToolTip("Watch the selected pairs, or all pairs if none are selected")
        stop_all_btn.setToolTip("Stop every running sync and watch")
```

Place these so each call comes after the matching button variable is assigned (e.g. the `add_btn`/`settings_btn` tooltips right after `settings_btn.clicked.connect(...)`, and the four `self.*`/`stop_all_btn` tooltips right after `stop_all_btn.clicked.connect(self.stop_all)`).

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest tests/test_main_window.py -k minimum_size -v`
Expected: PASS.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest -q`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/unisonmaster/main_window.py tests/test_main_window.py
git commit -m "feat: toolbar tooltips and a minimum window size

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

### Task 6: Window / app icon (P3)

**Files:**
- Modify: `src/unisonmaster/config.py`
- Modify: `src/unisonmaster/app.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces: `config.APP_ICON_SVG: Path`, and `config.ensure_assets()` now also writes the icon SVG.
- Consumes: nothing from other tasks.

- [ ] **Step 1: Write the failing test**

Add to `tests/test_config.py`:

```python
def test_ensure_assets_writes_app_icon(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CHECK_SVG", tmp_path / "check.svg")
    monkeypatch.setattr(config, "APP_ICON_SVG", tmp_path / "app-icon.svg")
    config.ensure_assets()
    text = (tmp_path / "app-icon.svg").read_text()
    assert text.startswith("<svg")
    assert "</svg>" in text
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest tests/test_config.py -k app_icon -v`
Expected: FAIL — `AttributeError: module 'unisonmaster.config' has no attribute 'APP_ICON_SVG'`.

- [ ] **Step 3: Add the icon asset in `config.py`**

Add the path constant next to `CHECK_SVG`:

```python
APP_ICON_SVG = CONFIG_DIR / "app-icon.svg"
```

Add the icon markup as a module-level constant (below `DEFAULT_SETTINGS`):

```python
_APP_ICON = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" rx="14" fill="#2f6feb"/>'
    '<g fill="none" stroke="#ffffff" stroke-width="4" '
    'stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M20 28 A14 14 0 0 1 44 22"/>'
    '<path d="M44 36 A14 14 0 0 1 20 42"/>'
    '</g>'
    '<path fill="#ffffff" d="M43 15 l4 9 -10 0 z"/>'
    '<path fill="#ffffff" d="M21 49 l-4 -9 10 0 z"/>'
    '</svg>'
)
```

Extend `ensure_assets()` to write it (after the `CHECK_SVG.write_text(...)` call):

```python
    APP_ICON_SVG.write_text(_APP_ICON)
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest tests/test_config.py -k app_icon -v`
Expected: PASS.

- [ ] **Step 5: Set the icon in `app.py`**

In `src/unisonmaster/app.py`, add the imports:

```python
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from .config import APP_ICON_SVG, ensure_assets
```

In `main()`, after `ensure_assets()` (and the `sweep_stale_wrappers()` call from Task 2), set the icon:

```python
    icon = QIcon(str(APP_ICON_SVG))
    app.setWindowIcon(icon)
```

And after `win = MainWindow()`:

```python
    win.setWindowIcon(icon)
```

- [ ] **Step 6: Run the full suite**

Run: `python -m pytest -q`
Expected: PASS.

- [ ] **Step 7: Manual smoke check (headed)**

Run: `./run.sh`
Expected: the window and taskbar show the blue sync-arrows icon; the app launches normally. Close it.

- [ ] **Step 8: Commit**

```bash
git add src/unisonmaster/config.py src/unisonmaster/app.py tests/test_config.py
git commit -m "feat: ship a generated app/window icon

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

## Self-review notes

- **Spec coverage:** H1 → Task 1; H2 → Task 2; H3 → Task 3; P1 → Task 5; P2 → Task 4; P3 → Task 6. All six items covered.
- **Type consistency:** `ssh_base_options(settings) -> list[str]` defined in Task 3 and consumed there in `conflicts.py`; `skipped_profiles() -> int` defined and consumed in Task 1; `sweep_stale_wrappers()` defined in Task 2 and consumed in Task 2's `app.py` edit; `APP_ICON_SVG` defined in Task 6 and consumed in Task 6's `app.py` edit. `app.py` is edited by Tasks 2 and 6 — both add to `main()` after `ensure_assets()`; no conflict.
- **Non-goals honored:** no rewrite of `profiles.json` on load (Task 1 only reads); no new deps; icon is runtime-only (no desktop entry).
