# Polish sweep: SyncEngine extraction, dedup, and UI niceties

**Date:** 2026-07-24
**Status:** Approved (design)

## Goal

A general quality pass across three axes the user named — *simplify the
process*, *improve the UI*, *make sync sturdy* — on an already-mature
codebase (~2,900 lines of source, ~1,570 lines of tests). This is not a
rewrite: the sync machinery is the most carefully engineered part of the
app and its behavior must be preserved exactly. The pass has four parts,
ordered so each lands with the full test suite green.

## Motivation / findings

The audit found one real structural smell and three smaller levers:

1. **`profile_row.py` (659 lines) does too much.** A single `QFrame`
   subclass is simultaneously the card widget, the unison `QProcess`
   supervisor, the stdout line-parser, the deletion-guard "round" state
   machine, and the orchestrator for hostkey/wipe recovery. It is the
   biggest file and the hardest to reason about in isolation.
2. **Duplicated `QProcess` + ssh-wrapper boilerplate** across
   `deletion_guard.py`, `conflicts.py`, and `profile_row.py`. A clean
   one-shot runner (`run_unison_job`) already exists in `deletion_guard`
   but the other two hand-roll the same env/wrapper/MergedChannels/decode
   dance, including the risk of leaking the temp `-sshcmd` wrapper.
3. **The 30 s poll-fallback interval is a magic number in three places**
   (`profile_row._unison_args`, `status_text.state_label`, README) — small
   drift risk.
4. **UI niceties** — no keyboard shortcuts, no log search/filter.

## Constraint that shapes the whole pass

The 635-line `test_profile_row.py` reaches deep into `ProfileRow`
internals (`row._handle_line`, `row._on_finished`, `row._round_ended`,
`row._pending_deletions`, `row._retry_timer`, `row._start_unison`,
`row._unison_args`, `row._poll_fallback`, …) and mixes engine-logic
assertions (`row._pending_deletions == {...}`) with UI-rendering
assertions (`row.status.toolTip()`, `row.state_label.text()`) in the same
tests. The module we most want to extract is therefore also the most
delicate and the most tightly tested.

**Decision (user-approved):** full split into a `SyncEngine`, but keep the
existing tests green as a regression oracle throughout — via *mechanical
repointing* of moved symbols, never a rewrite of test scenarios or
assertions.

## Part 1 — `SyncEngine` extraction

### New file `src/unisonmaster/sync_engine.py`

A `QObject` (no widgets) that owns all process/logic state and behavior,
moved **verbatim** from `ProfileRow`:

- **State:** `process`, `_askpass_file`, `_output_tail`, `_line_buf`,
  `_last_watch`, `_stopping`, `_poll_fallback`, `_restart_delay`,
  `_start_time`, `_pct`, `_activity_file`, `_retry_secs`,
  `_last_sync_saved`, `_held_deletions`, `_pending_deletions`,
  `_prompted_deletions`, `_deletions_dlg` handle, `_retry_timer`, and a
  reference to `profile` and `main` (for `main.log` / `main.report_progress`
  / `main.persist`, exactly as today).
- **Logic (moved verbatim):** `_unison_args`, `_start_unison`,
  `_on_output`, `_handle_line`, `_round_ended`, `_update_pending_badge`
  (logic part), `_report_progress`, `_clear_progress`, `_on_error`,
  `_on_finished`, `_restart_watch`, `_cleanup`, and the
  `run_sync` / `start_sync` / `start_watch` / `stop_watch` / `toggle_watch`
  / `stop` primitives' process-side halves.

### View interface (engine → row)

The engine holds a reference to a **view** (the `ProfileRow`) and calls it
for every UI/dialog side-effect. The row keeps ownership of the actual
dialogs so the delicate recovery UX is untouched:

- `on_status(state: str)` — row updates the status dot + state label.
- `on_progress(pct: int, detail: str)` / `on_progress_cleared()` — row
  updates its progress bar and forwards to `main.report_progress`.
- `on_activity(text: str)` — row's activity label.
- `on_pending_changed()` — row rebuilds the pending-deletions badge from
  `engine._pending_deletions`.
- `request_deletions_prompt()` — row opens `DeletionsDialog`.
- `request_hostkey_fix()` — row shows the hostkey `QMessageBox`.
- `request_wipe_recovery()` — row calls `offer_wipe_recovery`.

`ProfileRow` retains: the widget construction, button wiring, the dialog
methods (`edit_ignores`, `manage_conflicts`, `edit_profile`,
`delete_profile`, `_open_deletions_dialog`, `_offer_hostkey_fix`,
`deletions_handled`), `_set_status` / `_render_state_label` (UI), the
pending badge widget update, and the activity/progress widgets. It
delegates the action buttons to the engine primitives.

### Keeping tests green

Every test scenario and assertion stays identical. Where a symbol moved to
the engine, the reference is mechanically repointed:

- `row._pending_deletions` → `row.engine._pending_deletions`
- `row._on_finished(...)` → `row.engine._on_finished(...)`
- `row._handle_line(...)` → `row.engine._handle_line(...)`
- `row._round_ended()` → `row.engine._round_ended()`
- `row._unison_args(...)` → `row.engine._unison_args(...)`
- monkeypatched `row._start_unison` → `row.engine._start_unison`
- `row._poll_fallback`, `row._last_watch`, `row._start_time`,
  `row._retry_timer`, `row._restart_delay`, `row._last_sync_saved`,
  `row.process` → same names under `row.engine`
- `row._cleanup(...)` → `row.engine._cleanup(...)`

UI-widget assertions (`row.status.toolTip()`, `row.state_label.text()`,
`row.pending_btn.*`, `row.activity_label.*`) **stay on the row** — they
still pass because the engine drives them through the view callbacks.
Monkeypatches of dialog methods that stay on the row
(`row._open_deletions_dialog`) also stay on the row, because the engine
calls `view.request_deletions_prompt()` → `row._open_deletions_dialog()`.

The `StubMain` fixture is unchanged: the engine calls `main.log`,
`main.report_progress`, `main.persist` exactly as `ProfileRow` does today.

## Part 2 — Dedup `QProcess` boilerplate

Promote a single canonical one-shot runner into `unison_cmd.py`
(generalizing `deletion_guard.run_unison_job`):

```
start_unison_job(parent, profile, args, on_line, on_finished) -> QProcess
```

It builds env + `-sshcmd` wrapper, sets `MergedChannels`, wires
`readyReadStandardOutput` → `on_line(text)`, and `finished` →
(`cleanup_wrapper` + `on_finished(code)`), then starts `unison args+extra`.

- `deletion_guard.run_unison_job` becomes a thin re-export / is replaced by
  calls to the new helper.
- `conflicts.py` `_rescan` uses it (then writes `L\nq\n` and closes the
  write channel); `_resolve` uses it. The stat helper stays a direct `ssh`
  call (not a unison job) but shares the env/wrapper construction.
- The long-lived supervised process in `SyncEngine._start_unison` is
  different (needs `errorOccurred`, custom output buffering, retained
  handle) and keeps its own start path, but reuses
  `process_env_and_sshcmd` as today. No behavior change there.

## Part 3 — Single poll-interval constant

Define `POLL_INTERVAL_SEC = 30` once (in `config.py` or `unison_cmd.py`).

- `SyncEngine._unison_args` uses `str(POLL_INTERVAL_SEC)` for `-repeat`.
- `status_text.state_label` takes the interval as a parameter (keeping
  `status_text` Qt-free and pure) and renders
  `f"Watching (polling every {n} s)"`; the caller passes the constant.
- README table/text updated to reference the same value.

Existing `status_text` tests that assert the "every 30 s" string keep
passing because the default value is 30.

## Part 4 — UI niceties

### Keyboard shortcuts

Applied via `setShortcut` on the toolbar buttons, with the shortcut
appended to each tooltip:

- Add folder — `Ctrl+N`
- Settings — `Ctrl+,`
- Sync all — `Ctrl+Shift+S`
- Stop all — `Ctrl+.`
- Quit — `Ctrl+Q`

### Log filter

A slim `QLineEdit` ("Filter…") in the existing log header row. The log
keeps a bounded in-memory ring buffer of `(html, plaintext)` entries
(cap = current 5000-block limit). `log()` appends to the buffer and, if the
entry matches the active filter (case-insensitive substring on plaintext,
empty filter matches all), appends its html to the view. Changing the
filter text rebuilds the view from the buffer. The "Clear" button clears
both the buffer and the view.

## Sequencing (implementation order)

Each step ends with the full suite green:

1. **Part 3** — introduce `POLL_INTERVAL_SEC`, thread it through
   `status_text` and the (still in-place) `_unison_args`. Update README.
2. **Part 2** — extract `start_unison_job`; migrate `conflicts` and
   `deletion_guard` to it.
3. **Part 1** — extract `SyncEngine` in sub-steps, running the suite after
   each:
   a. Create `sync_engine.py`; move the process supervisor
      (`_start_unison`, `_on_output`, `_on_error`, `_on_finished`,
      `_restart_watch`, `_cleanup`, retry timer, backoff) + view callbacks
      for status/progress/activity; repoint the supervisor tests.
   b. Move the line-parser (`_handle_line` + regexes/noise) and the
      deletion-round state machine (`_round_ended`, pending/prompted
      sets, badge logic → `on_pending_changed`); repoint those tests.
   c. Move recovery routing (hostkey/wipe detection → `request_*`
      callbacks); repoint those tests. `ProfileRow` is now a thin widget.
4. **Part 4** — keyboard shortcuts, then the log filter (with a small test
   for the buffer/filter logic).

## Testing

- The existing suite is the primary regression oracle; it must stay green
  after every step (mechanical repointing only).
- New tests: `start_unison_job` shared helper behavior (wrapper cleanup on
  finish); `POLL_INTERVAL_SEC` threading (already covered by
  `status_text` tests via default); log ring-buffer filter logic.
- Manual smoke: launch the app, run a sync and a watch against the test
  server, exercise conflicts and a held deletion, confirm shortcuts and the
  log filter.

## Out of scope

- No change to the sync/watch/SSH protocol behavior, backoff timings, poll
  fallback logic, deletion-guard semantics, or recovery flows — only where
  the code lives, not what it does.
- No unrelated refactoring beyond the four parts above.
