# Deletion guard with confirmation dialog — design

Date: 2026-07-11
Status: approved

## Goal

No deletion is ever propagated automatically, in either direction. When a
sync would delete files (someone wiped or pruned the server, or the user
deleted files locally), UnisonMaster holds the deletions back, keeps
syncing everything else, and pops a dialog listing the held files so the
user can apply, restore, or postpone each one.

## Why this is needed

Syncs run with `-batch -auto -prefer newer`, so unison propagates any
non-conflicting deletion silently — with watch mode on, within seconds of
it happening on the server. Unison's built-in `confirmbigdel` (on by
default) only aborts when a replica root was **completely** emptied;
partial deletions (e.g. someone removes `src/` on the server) sail
through.

Verified with unison 2.54.0:

- `-nodeletion <root>` skips deletions on that root, syncs everything
  else, exits 1, and prints one parseable line per held file:
  `skipped: <path> (would delete a file with nodeletion or
  nodeletionpartial set)`. The root argument must be the exact root
  string passed on the command line.
- A fully emptied replica aborts (exit 3) with `The root of one of the
  replicas has been completely emptied.` before any plan is applied.

## Behaviour

- Every sync and watch invocation (`profile_row._unison_args`) adds
  `-nodeletion <local root>` and `-nodeletion <remote root>` (same
  strings as `roots()` returns), gated by a global setting.
- Output parsing collects `skipped: … (would delete …)` lines into a set
  of relative paths. Direction per path: if the file exists under the
  local root it was deleted on the remote; otherwise it was deleted
  locally.
- Manual sync: exit 1 with held deletions is **not** a failure — the row
  reports success-with-warnings and the dialog opens.
- Watch mode: the process stays alive between rounds, so skipped lines
  are accumulated per round and evaluated when the round ends (on
  `Synchronization complete`). Held deletions must not trigger the
  retry/backoff path.
- Whole-replica abort (`completely emptied` in the output, exit 3):
  special warning dialog; in watch mode the watch is **stopped** first —
  otherwise the supervisor would retry against the same abort forever.

## Dialog `DeletionsDialog` (new module `deletion_guard.py`)

Same visual pattern as `ConflictsDialog` (card list, per-file and bulk
actions, resolution reruns unison as a separate QProcess):

- Each card: relative path, direction ("deleted on remote" / "deleted
  locally"), and two buttons:
  - **Apply deletion** — rerun `unison <roots> -batch -auto
    <common_args> -path <rel>` (no `-nodeletion`), propagating the
    delete to the surviving side.
  - **Restore** — rerun with `-force <root that still has the file>
    -path <rel>`, copying it back.
- Bulk buttons: **Apply all** / **Restore all** (single rerun with
  multiple `-path` args).
- **Close** postpones: files stay put; unison keeps holding them each
  round and the row keeps showing the pending badge.

Whole-replica variant: no file list (nothing was scanned), a warning
text naming which side looks emptied, and three actions — **Restore
everything** (`-force <surviving root>`), **Delete everything too**
(single rerun with `-confirmbigdel=false`), **Do nothing**.

## Anti-spam / row state

Each `ProfileRow` remembers the set of (path, direction) pairs it last
prompted for. The dialog auto-opens only when the set gains new entries.
While any deletions are pending, the row shows a clickable warning
("N deletions pending") that reopens the dialog; it clears when a round
ends with no skipped deletions.

## Settings

One global checkbox in the settings dialog: **"Confirm deletions before
propagating them"**, key `deletion_guard`, default `True`, stored via
`config.py` defaults. Off = today's behaviour (unmodified args, no
parsing, no dialog).

## Error handling

- `-nodeletion` with a root string that doesn't match kills unison with
  exit 3 ("not uniquely identifying one of the current roots") — args
  must reuse the exact strings from `roots()`; covered by a test.
- If a rerun from the dialog fails, log the tail and rescan/refresh the
  pending list (same recovery as `ConflictsDialog._apply_finished`).
- Files deleted on both sides never appear (unison reconciles them as
  identical changes).

## Testing

Unit tests (no network, following `tests/test_unison_cmd.py` style):

- args builder: both `-nodeletion` flags present exactly matching the
  roots, absent when the setting is off; dialog reruns build the right
  `-path` / `-force` / `-confirmbigdel=false` combinations.
- output parsing: `skipped: … (would delete …)` lines → paths, ignoring
  unrelated `skipped:` reasons; detection of the `completely emptied`
  abort message.
- direction classification from local existence (tmp dir fixture).
- row state: exit 1 + held deletions → warning, not failure; new-vs-seen
  pending sets decide whether the dialog auto-opens.
