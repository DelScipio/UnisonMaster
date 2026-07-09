# UnisonMaster improvement roadmap — design

Date: 2026-07-09
Status: approved

## Goal

Improve the app across four axes the user selected — new features, robustness
and tests, UX polish, and packaging — as a sequence of phases. Each phase
after this document gets its own spec → plan → implementation cycle. This
document fixes the roadmap and fully designs the first sub-project
(Phases 0–1).

## Roadmap

| Phase | Scope |
|---|---|
| 0 | Commit the finished ignore-packs work (baseline) |
| 1 | Backfill tests for existing pure logic; harden watch supervisor |
| 2 | Dry-run preview: show what a sync would change before propagating |
| 3 | Sync history: persisted per-pair run records + history dialog |
| 4 | System tray + background mode |
| 5 | UX polish: shortcuts, first-run experience, conflict-manager refinements |
| 6 | Packaging: desktop entry, icon, GitHub Actions CI, PyPI (Flatpak/AppImage later if wanted) |

Sequencing rationale: features land on a tested base (1 before 2–4); the
tray touches app lifecycle the most, so it goes last of the features (4);
packaging goes last so CI ships with a real test suite (6). Scheduling and
bandwidth throttling were considered and cut.

### Phase summaries (to be spec'd individually later)

- **Dry-run preview (2):** per-pair *Preview* button runs unison without
  propagating — reusing the scan machinery in `conflicts.py` — and lists
  pending changes (file, direction, size) in a dialog with a "Sync now"
  action.
- **Sync history (3):** per-run record (timestamp, duration, files
  transferred, result/error) appended to a capped per-pair store under
  `~/.config/UnisonMaster/`; a history dialog per pair and a "last sync"
  summary on each card.
- **Tray + background (4):** `QSystemTrayIcon` with aggregate status,
  minimize/close-to-tray (close-to-tray as an opt-in setting), error
  notifications, and a tray menu that can stop all daemons and quit
  cleanly.
- **UX polish (5) and Packaging (6):** scoped concretely when reached.

## First sub-project: Phases 0–1

### Phase 0 — land pending work

One commit containing the already-finished ignore-packs feature:
`gitignore_db.py`, the `wizard.py` and `profile_row.py` changes, the
`tests/` directory, and the accompanying `README.md` / `pyproject.toml`
edits. The feature is complete, spec'd
(`2026-07-06-gitignore-packs-design.md`) and its 12 tests pass; nothing is
modified, only committed.

### Phase 1 — robustness & tests

New test modules under `tests/`, mirroring source modules, plain pytest
with the existing `conftest.py` Qt setup. No new dependencies.

- **`tests/test_unison_cmd.py`** — the command and sshargs builders:
  roots construction (user/host/port/path), ControlMaster/keepalive
  options always present, cipher and compression options only when
  enabled in settings, `-maxthreads`/`-copythreshold` propagation,
  `-servercmd` only when a remote unison path is set, ignore flags, and
  sshpass wrapping via `SSHPASS` (never on the command line).
- **`tests/test_gitignore_db.py`** — `convert()`, table-driven from the
  conversion table in the gitignore-packs spec: comments/blank lines
  dropped, negations counted, dir-only slashes stripped, `**/x` → `Name`,
  `x/**` → `Path`, bare patterns → `Name`, anchored patterns → `Path`,
  leftover `**` counted unsupported, escapes unescaped, in-template
  dedup with order preserved.
- **`tests/test_config.py`** — profiles save/load round-trip, file mode
  `600` on `profiles.json`, settings defaults when `settings.json` is
  absent, tolerance of missing/unknown keys in existing files.
- **Watch-supervisor hardening** — verify (and fix where wrong) in
  `profile_row.py`: backoff grows 5 s → 60 s and resets after a healthy
  run, fsmonitor-missing detection triggers the 30 s polling fallback
  exactly once, and stopping a pair cancels any pending restart timer.

Where logic is trapped inside UI classes, extract it into pure
module-level functions in the same file (the pattern `profile_row.py`'s
tested helpers already follow) rather than adding new modules.

### Success criteria

- Every `convert()` branch and every builder flag combination covered.
- Watch-supervisor edge cases above covered by tests.
- Full suite passes headless in under 1 second.

### Error handling & testing notes

This sub-project is itself tests; no user-facing error behavior changes
except bugs found in the watch supervisor, each of which gets a failing
test first, then the fix.
