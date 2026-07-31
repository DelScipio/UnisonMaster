# UI and log polish sweep

Status: approved for planning
Date: 2026-07-31

## Goal

Three complaints, one sweep:

1. **The cards are cluttered.** Six buttons per pair, plus five in the toolbar. State is
   carried by a single `●` glyph that differs only in colour.
2. **The log is unreadable.** Lines from different pairs interleave with nothing to tell
   them apart, they are raw unison jargon (`[END] copying x`), and they arrive as one flat
   undifferentiated wall.
3. **The commands are unreadable.** Every sync writes a ~600-character `$ unison …` line
   into that same log.

Nothing about how syncing *works* changes. This is presentation, plus the code moves
needed to make the presentation testable.

## Non-goals

- No change to the sync/watch state machine, the deletion-guard rounds, the watch backoff,
  or either recovery path (host key, replica wipe).
- No unison flags are removed. Every flag currently emitted is load-bearing:
  `-batch -auto -prefer newer` for unattended operation, `-times` (without it every file
  looks modified on the next run), the `-sshargs` ControlMaster/keepalive block (the SSH
  speedup), and the `-sshcmd` wrapper (the `Sys_blocked_io` fix, unison issue #605).
  `-nodeletion`, `-maxthreads`, `-copythreshold`, `-servercmd` and `-ignore` are already
  conditional on configuration.
- No change to the on-disk formats. `profiles.json` and `settings.json` keep their current
  keys, defaults, and semantics.

## Architecture

Four units, each usable and testable on its own.

| Unit | Status | Responsibility | Depends on |
|---|---|---|---|
| `log_model.py` | new | `LogEvent` record; `classify(line)`; `command_summary(profile, watch)` | nothing (no Qt) |
| `log_panel.py` | new | The log widget: owns the event buffer, renders it, filters it | `log_model` |
| `icons.py` | new | Named SVG sources; writes them to disk; `icon(name, colour) -> QIcon` | `config` |
| `unison_cmd.build_argv()` | new function | The sync/watch argv, in one place | existing helpers |

`log_model.py` holds no Qt import on purpose. Every translation and level decision is a
pure function of a string, so the tests are string-in/record-out with no widget fixture.

### Data flow

```
unison stdout
  → SyncEngine._on_output          (split on \r and \n, unchanged)
  → SyncEngine._handle_line        (progress/spinner/noise interception, unchanged)
  → log_model.classify(raw)        NEW: see signature below
  → MainWindow.log_event(pair, level, message)
  → LogPanel.append(LogEvent)
  → rendered, if it passes the pair / level / substring filters
```

`MainWindow.log(text)` stays as a shim for application-level messages that belong to no
pair ("Settings saved…", "Skipped 2 invalid saved profiles"). It builds a pair-less
`LogEvent` at info level. This keeps the 27 existing `main.log()` call sites working and
lets them migrate mechanically rather than all at once.

### Why the parsing moves

`SyncEngine._handle_line` already classifies unison output — it recognises progress lines,
the scan spinner, `Connected [`, `Nothing to do`, `Synchronization complete`, `[END] `,
and the noise list. Meanwhile `MainWindow._line_color` independently guesses a colour by
matching keyword tokens against `_ERROR_WORDS` / `_WARN_WORDS`. That is two parsers for
one stream, and the second one has no idea what the lines mean.

`classify()` replaces the second parser with the first one's knowledge, in a module with no
widgets in it. `_line_color`, `_ERROR_WORDS`, `_WARN_WORDS`, `_SUCCESS_SNIPPETS` and
`_TOKEN_STRIP` are deleted from `main_window.py`.

### classify() contract

```python
def classify(line: str) -> tuple[Level, str] | None
```

- `Level` is one of `"info"`, `"ok"`, `"warn"`, `"error"` — a `str` alias, not an enum, so
  events stay trivially comparable in tests.
- `None` means **drop this line**: it is chrome, not information. Only the reconcile column
  header (`local remote`) and `[BGN] …` lines return `None`.
- Every other input returns a pair. Unrecognised input returns `("info", line)` — the
  verbatim passthrough.
- `classify()` never raises, for any input, including empty and non-UTF-8-decodable strings.

Progress lines, the scan spinner, and the `_NOISE_SNIPPETS` list are intercepted by
`SyncEngine._handle_line` *before* `classify()` is reached, exactly as today. `classify()`
does not need to know about them.

## Component: cards

`ProfileRow` becomes the compact layout, three zones: a state-coloured 3px stripe, the
body, and the actions on the title line.

```
[✓] ⌾ GammaSegmenter          Syncing · 62%   [▽][⑂][✎] [⟳ Sync] [◉ Watch] [⋯]
    🗀 ~/proj/gamma  ⇄  🖧 johnwick:2222 /srv/gamma
    ▬▬▬▬▬▬▬▬▬▬▬▬▬░░░░░░░
    Copying headANT/1909.jpg — 139 MiB of 2.38 GiB · 2.4 MiB/s · 13:30 left
```

- **State shapes, not just colours.** The six states get six distinct glyphs — idle
  (hollow circle), connecting (plug), syncing (refresh arrows), watching (broadcast arcs),
  retrying (clock-arrow), failed (alert circle). Readable without colour vision and
  without hovering for the tooltip. The stripe repeats the state colour down the card edge
  so eight pairs can be scanned at a glance.
- **Collapse when idle.** The progress bar and activity label are only laid out while a
  sync is active, so an idle card is two rows.
- **Demoted secondaries.** Ignores, Conflicts and Edit become icon-only buttons with
  tooltips. Sync and Watch keep their labels and their accent/green treatment.
- **`⋯` menu.** *Open local folder*, *Copy full command*, *Remove pair* (destructive
  styling). Delete stops being one stray click away from a configured pair.
  *Copy full command* is available at any time, not only during a run: it copies
  `build_argv(profile, watch=False, poll_fallback=False)` — the command that *would* run
  now, given the current profile and settings.
- **Shorter paths.** `ssh://user@host:port/path` renders as `johnwick:2222 /srv/gamma`;
  `$HOME` renders as `~`. The full URI, including the user, stays in the tooltip.
- **Deletion badge** gets its own row beneath the path line when non-empty. It does not
  fit on the title line, and it must not push the action buttons around when it appears.

### Compatibility constraint

`tests/test_profile_row.py` (635 lines) reaches into `row.status`, `row.state_label`,
`row.watch_btn`, `row.pending_btn` and `row.activity_label`. Those attribute names are
preserved verbatim; only what they render changes. The engine→view interface documented at
the top of `sync_engine.py` — `display_name`, `_set_status`, `_set_activity`,
`show_progress`, `hide_progress`, `current_state`, `is_watch_on`, `set_watch_on`,
`set_sync_enabled`, `on_pending_changed`, `request_deletions_prompt`,
`request_hostkey_fix`, `request_wipe_recovery` — is unchanged.

## Component: icons

`icons.py` holds the SVG sources as strings and writes them to
`~/.config/UnisonMaster/icons/`, mirroring the existing `config.ensure_assets()` pattern
that already writes `check.svg` and `app-icon.svg`. No new dependency, no icon theme to
install, identical rendering on every distro.

Sources carry a `@C@` placeholder in place of `stroke=`/`fill=`. `icon(name, colour)`
substitutes the colour, writes the variant once, and caches the resulting `QIcon` keyed by
`(name, colour)` — state icons need per-state colours, action icons need one neutral.

Set: `sync`, `watch`, `filter`, `merge`, `edit`, `trash`, `folder`, `server`, `swap`,
`more`, `idle`, `plug`, `clock`, `alert`, `warn`.

## Component: log panel

Header row: `[All pairs ▾] [All levels ▾] [Filter…] [Clear]`. The pair dropdown is
rebuilt as pairs are added and removed. Levels are *All* / *Warnings and errors* /
*Errors only*.

Each line renders as `time · pair · level-icon · message`. The pair name takes its colour
from a fixed six-entry palette, indexed by a stable hash of the pair name, so a given pair
is the same colour in every session. Six is enough to disambiguate a realistic number of
simultaneously-active pairs; collisions beyond that are acceptable because the name itself
is still written out on every line.

`LogPanel` owns a `deque[LogEvent]` capped at 5000 — the same cap the current
`_log_entries` uses — and rebuilds the view when a filter changes. Buffered events are
never lost to filtering, which is how the existing filter already behaves.

### Translations

| Unison output | Rendered |
|---|---|
| `[END] copying x` | `↑ Copied x` (ok) |
| `[END] updating x` | `↓ Updated x` (ok) |
| `[END] deleting x` | `✕ Deleted x` (warn) |
| `skipped: x (would delete y)` | `⚠ Held back deletion of x` (warn) + *review* link |
| `Nothing to do` | `✓ Already up to date` (ok) |
| `Synchronization complete (N items…)` | `✓ Synced — N items in T s` (ok) |
| `Connected [//host//path…]` | `Connected to host` (info) |
| `Host key verification failed` | error |
| anything unrecognised | passed through **verbatim**, info level |

The final row is a requirement, not a fallback: no unison output is ever swallowed. A
future unison version that changes its wording degrades to today's behaviour — raw text in
the log — rather than going silent.

`T` in the summary line is elapsed wall time, computed from the engine's existing
`_start_time`. **Byte totals are not available**: unison's summary line reports item counts
only. The result line reports items and elapsed time, and nothing else.

### Command summary

`command_summary()` renders the argv as one line:

```
$ unison ~/proj/gamma ⇄ johnwick /srv/gamma · 3 ignores
```

with `· deletion guard on` appended when the guard is enabled and `· watch` when watching.
The full argv is reachable from *Copy full command* in the card's `⋯` menu and remains
pasteable into a terminal verbatim.

## Component: build_argv

`unison_cmd.build_argv(profile, watch, poll_fallback) -> list[str]` composes the sync/watch
argv — roots, `-batch -auto -prefer newer`, deletion-guard args, common args, and the
`-repeat` flag — replacing `SyncEngine._unison_args`. After this, `sync_engine.py` contains
no argv knowledge.

`roots()`, `common_args()` and `deletion_guard_args()` stay public. `conflicts.py` (scan,
force-resolve) and `deletion_guard.py` (list, apply, restore) compose their own differently
shaped invocations from them; folding those into `build_argv` would mean four call sites
sharing an API shaped like none of them.

## Component: settings dialog

The dialog splits into a visible section and an *Advanced* disclosure. Same six stored
keys, same defaults, same semantics — layout only.

- **Visible:** Deletion guard · SSH compression · Parallel transfers.
- **Advanced:** Fast ciphers · Resume large files.

*Resume large files* folds the two `large_file_*` keys into one checkbox with an inline
threshold spinner that is enabled only when the checkbox is on. Both keys are still written
to `settings.json` unchanged.

The split follows what a user has reason to touch. Deletion guard is a safety decision and
stays in front. Fast ciphers is an optimisation with a correct default and a built-in
fallback, so it goes behind the disclosure.

## Error handling

Every error path keeps its current logic. Host-key recovery, replica-wipe recovery, the
watch restart backoff, `FailedToStart`, and the fsmonitor polling fallback are untouched —
they simply log through `classify()`, which assigns them a level from meaning rather than
from keyword matching. This removes a known class of miscolouring: today a filename
containing the token `error` colours its line red.

`classify()` itself must not raise, per its contract above; any line it does not recognise
takes the verbatim-passthrough path.

## Testing

New:

- `test_log_model.py` — `classify()` over captured real unison output covering every row of
  the translation table, plus unknown-line passthrough and the guarantee that `classify`
  never raises on arbitrary input. `command_summary()` for guard on/off, watch/one-shot,
  and ignore counts.
- `test_log_panel.py` — filtering by pair, by level, by substring, and in combination;
  buffered events reappear when a filter is cleared; the 5000-event cap holds.

Extended:

- `test_unison_cmd.py` — `build_argv` output asserted equal to the current
  `roots + [-batch -auto -prefer newer] + deletion_guard_args + common_args` composition
  across guard on/off × one-shot/watch/poll-fallback. This makes the consolidation
  provably behaviour-preserving rather than visually plausible.

Moved:

- `test_main_window.py`'s log assertions move to `test_log_panel.py`.

Unchanged and must stay green: all 635 lines of `test_profile_row.py`, which is the
regression net over the engine↔view interface.

## Build order

Four stages, each one shippable on its own and each leaving the test suite green. This is
one plan rather than four because stages 2 and 4 both consume stage 1's output, and the
card rewrite in stage 3 is what makes the log's *review* link reachable.

1. **`build_argv` + `log_model`.** Pure code, no widgets, no visible change. Establishes
   `classify()` and the command summary under test before anything renders them.
2. **`log_panel` + `MainWindow` migration.** The log becomes tagged, translated and
   filterable. Visible win, and it lands before the risky part.
3. **`icons` + the card rewrite.** The largest diff and the only stage that can break
   `test_profile_row.py`.
4. **Settings dialog split.** Independent of everything above; last because it is the
   smallest and the easiest to drop if scope needs cutting.

## Risks

- **The card rewrite is the risky part.** `ProfileRow` is the widget the deletion-guard and
  progress tests drive. Mitigation: preserve the five attribute names above, change layout
  and rendering only, and run `test_profile_row.py` after every layout commit rather than
  at the end.
- **`classify()` swallowing output.** Mitigation: the verbatim-passthrough default, tested
  explicitly.
- **27 `main.log()` call sites.** Mitigation: the shim keeps them all working, so the
  migration to `log_event()` can be incremental and per-caller.
