# UI pass and feature hardening — design

Date: 2026-07-21
Status: approved

## Goal

A focused polish-and-harden pass over the existing app. No new features:
every item tightens a surface or an edge case that already exists. Each
hardening item lands a failing test first, then the fix; UI-polish items
are verified by the existing headless test harness plus a manual look.

## Scope

Six items in two groups, all low-risk and self-contained.

### Hardening

**H1 — Validate `profiles.json` on load.**
`load_profiles()` in `config.py` today only catches `OSError` /
`json.JSONDecodeError`. A syntactically valid JSON of the wrong shape (a
top-level object instead of a list, a list containing a non-dict, or a
profile dict missing a required key such as `local`/`host`/`user`/`port`/
`remote`) passes through and crashes the app at startup when `MainWindow`
iterates the profiles and `ProfileRow` dereferences `profile["local"]`.

Fix: `load_profiles()` returns only well-formed profiles. A well-formed
profile is a `dict` containing all required keys
(`local`, `host`, `user`, `port`, `remote`). Non-list top-level → `[]`.
Non-dict or missing-key entries are dropped. Dropped entries are surfaced
via a module-level list or a returned count so `MainWindow` can log
"Skipped N invalid saved profiles." Required-key set is defined as a
module constant so it stays in sync with `ProfileDialog.profile()`.

Never rewrite the file on load (a transient bad edit must not be
destroyed); the file is only rewritten on the next explicit `persist()`.

**H2 — Sweep stale SSH wrapper temp files.**
`process_env_and_sshcmd()` writes `unison_ssh_*.sh` into the system temp
dir and relies on `cleanup_wrapper()` at process exit. A crash or SIGKILL
leaks them permanently. Add `sweep_stale_wrappers()` in `unison_cmd.py`
that globs `tempfile.gettempdir()/unison_ssh_*.sh` and unlinks each
(ignoring `OSError`), called once from `app.main()` after `ensure_assets()`.
It must never raise. It only removes files matching that exact prefix
pattern, so nothing else in the temp dir is touched.

**H3 — Conflicts' remote `stat` reuses the shared SSH master.**
`ConflictsDialog._fetch_remote_times()` builds its own `ssh` argv with only
`-p <port>` and `-o StrictHostKeyChecking=accept-new`, omitting the
`ControlMaster`/`ControlPath`/`ControlPersist` options every other
invocation shares. Result: it cannot reuse the authenticated master, so it
may re-prompt for the host key or password and pays a fresh handshake.

Fix: introduce `ssh_base_options(settings) -> list[str]` in `unison_cmd.py`
returning the shared `-o` tokens as a flat argv list
(`["-o", "StrictHostKeyChecking=accept-new", "-o", "ControlMaster=auto", …]`,
including the cipher/compression toggles). `_ssh_options()` (the `-sshargs`
string builder) is refactored to join this same list, so the two callers
can never drift. `_fetch_remote_times()` uses the list directly as ssh
argv (with its own `-p <port>`). The socket dir must already exist, which
`ssh_base_options` guarantees the same way `_ssh_options` does today.

### UI polish

**P1 — Tooltips and a minimum window size.**
Toolbar buttons (`Add folder`, `Settings`, `Select all`, `Sync all`,
`Watch all`, `Stop all`) get concise tooltips matching the card buttons'
style. `MainWindow` gets `setMinimumSize(640, 420)` so the card button row
can't be collapsed into overlap by shrinking the window. Values chosen to
keep the six card buttons on one line at the minimum.

**P2 — Log-coloring false positives.**
`MainWindow._line_color()` matches `error`/`failed`/`warning`/… as bare
substrings against every line, including per-file paths, so a file named
`error.log` or a path containing `failed` is miscolored. Tighten to
token matching: a keyword colors a line only when it appears as a
standalone whitespace-separated token (after stripping surrounding
punctuation), so a path token like `error.log` or `src/failed_test.py`
no longer matches while `Fatal error:` and `skipped:` still do. Keep the
existing `$`-prefix (command) and success-phrase rules. This is pure formatting;
covered by a small unit test on the now-extracted matching (the method is
already `@staticmethod`, so it is directly testable).

**P3 — Window / app icon.**
The app ships no icon. Generate a small sync-glyph SVG asset the same way
`ensure_assets()` writes `check.svg` (two arrows / folders in the existing
accent blue `#2f6feb`), write it to `CONFIG_DIR/app-icon.svg`, and set it
via `QApplication.setWindowIcon(QIcon(path))` in `app.main()` and on the
`MainWindow`. Cosmetic only; no packaging/desktop-entry work.

## Testing

- **H1:** extend `tests/test_config.py` — non-list JSON → `[]`; list with a
  non-dict entry drops it; a dict missing a required key is dropped; a
  fully valid list round-trips unchanged; the skipped-count is reported.
- **H2:** new test — create a temp dir with `unison_ssh_x.sh` plus an
  unrelated file, run the sweep, assert only the wrappers are gone and the
  call never raises when the dir is empty/missing.
- **H3:** extend `tests/test_unison_cmd.py` — `ssh_base_options()` contains
  the ControlMaster/ControlPath/keepalive tokens and honors the cipher /
  compression settings; `_ssh_options()` string equals the joined list
  (guards against drift).
- **P2:** unit test the color rules — `error.log` as a file line is NOT
  red; `Fatal error: …` IS red; `$ unison …` is the command color;
  success phrases stay green.
- **P1/P3:** no behavioral tests; verified by the suite still passing
  headless and a manual look.

## Non-goals

No keyboard shortcuts, first-run redesign, tray, history, or dry-run
(those are separate roadmap phases). No desktop entry / packaging beyond
the runtime icon. No rewrite of `profiles.json` on load.
