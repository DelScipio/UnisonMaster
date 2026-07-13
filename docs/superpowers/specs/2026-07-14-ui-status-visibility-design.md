# UI status visibility — design

Date: 2026-07-14
Status: approved

## Goal

Make the main window explain what it is doing without hover tooltips or
reading the log: each folder-pair card gets a visible state label and a
current-activity line, and an empty list shows a short first-run guide
instead of blank space. No new features — only surfacing state the app
already tracks.

## Why this is needed

Today the only per-pair state indicator is a small colored dot whose
meaning lives in a hover tooltip. There is no last-sync information, the
fsmonitor→polling fallback is announced once in the log and then
invisible, and during a transfer the current file appears only in the
bottom status bar (which cycles between pairs). A first launch shows an
empty gray area with no hint of what to do.

## 1. State label on each card

A text label in the card header, next to the existing colored dot (the
dot stays as the color cue). Text per state, driven by the existing
`_set_status()` state machine in `profile_row.py` — no new states:

| state    | label                                             |
|----------|---------------------------------------------------|
| idle     | `Idle · synced 14:32` (omit suffix if never synced) |
| connect  | `Connecting…`                                     |
| running  | `Syncing 45%` (plain `Syncing…` before the first % line) |
| watching | `Watching (instant)` / `Watching (polling every 30 s)` per `_poll_fallback` |
| retry    | `Reconnecting in 10 s` (static text, no live countdown) |
| error    | `Failed — see log`                                |

Last-sync timestamp:

- Recorded when a round ends successfully (`Synchronization complete` /
  `Nothing to do`, and exit 0 of a manual sync).
- Persisted in the profile dict as `last_sync` (unix epoch float) via the
  existing `persist()` path, so it survives restarts.
- Formatted as `HH:MM` when today, `YYYY-MM-DD HH:MM` otherwise.

Formatting lives in a pure helper (state + context → label string) so it
is unit-testable without Qt.

## 2. Activity line under the progress bar

A second, subtle (object name `subtle`) label between the progress bar
and the buttons row. Visible only while a unison process is doing work;
hidden when idle, failed, or quietly watching.

Content by phase, from output already parsed in `_handle_line`:

- **Scanning:** the path from the spinner lines (`\ path/to/file`)
  currently discarded — shown as `Checking path/to/file`.
- **Transferring:** the most recent per-file action line (the lines
  already forwarded to the log) plus the `%`-line detail, e.g.
  `img_1909.jpg · 2.4 MiB/s · ETA 13:30`.

Long paths are middle-elided (Qt elide on the label, not string
truncation). Updates are cheap label `setText` calls; no extra timers.

## 3. Empty-state panel

When `rows` is empty, the scroll area shows a centered panel instead of
the blank list:

- One line: what the app does (keep local folders in sync with a remote
  server over SSH, powered by Unison).
- Mini glossary, one line each: **Sync** — one-shot two-way sync now;
  **Watch** — keep continuously in sync; **Conflicts** — review files
  changed on both sides.
- An **Add folder** button wired to the same `add_profile` slot.

The panel hides as soon as the first pair is added and reappears if the
last pair is deleted. No persistent help button, no first-run flag.

## Out of scope

- Toolbar tooltips / button relabeling.
- Changes to the log console or the cycling bottom status bar.
- Live countdown for the retry state.

## Error handling

- The label follows the same state transitions as the dot, so failure
  and retry paths need no new logic — only text.
- `_poll_fallback` is only known after the first watch attempt fails;
  the label simply re-renders on the restart, same as the dot today.
- A missing/corrupt `last_sync` value in the profile is ignored (label
  falls back to plain `Idle`).

## Testing

- Unit tests for the pure formatting helper: every state, percent
  substitution, poll fallback, timestamp today/older/never, elide-safe
  activity text assembly if any non-Qt string logic exists.
- Qt wiring (labels showing/hiding, empty-state swap) verified manually.
