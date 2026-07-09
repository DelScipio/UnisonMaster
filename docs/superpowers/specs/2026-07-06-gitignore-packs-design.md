# Ignore packs from github/gitignore — design

Date: 2026-07-06
Status: approved

## Goal

Let the user add whole packs of common ignore patterns (Python, Node, Rust,
…) from the public github/gitignore template database, converted to Unison
ignore syntax, with a search-as-you-type picker and a preview before
inserting.

## Module `gitignore_db.py` (no UI)

- **Index**: one request to the GitHub trees API
  (`/repos/github/gitignore/git/trees/HEAD?recursive=1`) lists every
  `*.gitignore` in the repo (root, `Global/`, `community/`) — ~250
  templates. Template name = path without the `.gitignore` suffix.
- **Templates**: fetched on selection from
  `raw.githubusercontent.com/github/gitignore/HEAD/<path>`.
- **Cache**: `~/.config/UnisonMaster/gitignore/` (`index.json` +
  `<name>.gitignore`, `/` mapped to `__`). Fresh for 7 days; on network
  failure a stale cache is still used — it only errors when nothing was
  ever downloaded.
- **Network**: `QNetworkAccessManager` (QtNetwork ships with PySide6);
  async signals, no threads, no new dependencies.
- **Converter** (pure function `convert(text)` → `(patterns, negations,
  unsupported)`):

| gitignore | Unison |
|---|---|
| blank / `#comment` | dropped silently |
| `!negation` | skipped, counted (Unison `-ignore` can't express it) |
| trailing `/` (dir-only) | stripped — ignoring the dir covers its contents |
| `**/x` (single segment) | `Name x` |
| `x/**` | `Path x` |
| no `/` (e.g. `*.py[cod]`) | `Name <pattern>` (Unison globs support `*?[]`) |
| contains `/` (anchored; leading `/` stripped) | `Path <pattern>` |
| leftover `**` (e.g. `a/**/b`) | skipped, counted as unsupported |
| `\#` / `\!` escapes | unescaped literal |

Duplicates within one template are dropped, order preserved.

## Dialog `IgnorePacksDialog` (in `wizard.py`)

Opened from a **Packs…** button next to the presets in the ignore wizard.

- Search field on top — filters the template list live on every keystroke
  (case-insensitive substring).
- Template list (left) · read-only preview (right) showing the converted
  Unison patterns for the selected template.
- Status line under the preview: `N patterns · X negations skipped ·
  Y unsupported skipped` (zeros omitted).
- **Insert** stages the previewed patterns into the wizard's staging list,
  deduplicated, exactly like the preset chips.

## Error handling

No network and no cache → message inside the dialog ("could not download
the template catalog"). GitHub API rate limit (60/h unauthenticated) hits
the same path; the 7-day cache makes it unlikely in practice.

## Verification

Offline unit test of `convert()` against real `Python.gitignore` /
`Node.gitignore` content; headless dialog instantiation; manual test of
the full networked flow.
