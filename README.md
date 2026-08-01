# UnisonMaster

> A minimal, dark-themed desktop GUI for keeping local folders in sync with a remote server over SSH, powered by [Unison](https://github.com/bcpierce00/unison).

Built with Python and PySide6. Add folder pairs, sync them on demand, or keep them continuously in sync with a supervised daemon-style watch mode.

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Qt](https://img.shields.io/badge/GUI-PySide6-41cd52)
![Platform](https://img.shields.io/badge/platform-Linux-lightgrey)
![License](https://img.shields.io/badge/license-MIT-green)

## Features

- **Folder pairs** — local folder ⇄ `ssh://user@host:port/path`, managed as compact cards with a per-pair name, a state icon and colour stripe, and actions on the title line. Ignores, conflicts and edit are icon buttons; *Open local folder*, *Copy full command* and *Remove pair* live in the ⋯ menu.
- **One-shot sync** — batch mode with `-prefer newer`, no prompts.
- **Watch mode (daemon)** — continuous sync via `unison -repeat watch`, supervised:
  - auto-restarts with exponential backoff (5 s → 60 s) if the connection drops;
  - automatically falls back to 30-second polling when `unison-fsmonitor` is not available on the remote.
- **Fast SSH** — all connections share one authenticated SSH master per host (`ControlMaster`/`ControlPersist`), so repeated syncs, watch restarts, and conflict scans skip the handshake (and the password with `sshpass`); keepalives (`ServerAliveInterval`) detect dead connections in ~30 s instead of hanging.
- **Transfer settings** — global *Settings* dialog: deletion guard, SSH compression for slow links, and number of parallel transfers up front; fast AES-GCM ciphers (with automatic fallback) and rsync-based resume for interrupted large files behind *Advanced*, which opens itself whenever something inside it is off its default.
- **Transfer progress** — unison's `%`/ETA output is parsed into a slim per-card progress bar plus a status bar at the bottom that cycles between all active syncs every few seconds; the log stays clean (files only, no progress spam or blank lines).
- **Conflict manager** — per-pair *Conflicts* button scans the pair without propagating anything, lists files changed on both sides with local/remote modification times (newest highlighted), and resolves each file — or all of them — in either direction (`local ➜ remote` / `remote ➜ local`).
- **Ignore patterns** — free-form editor in native Unison syntax (`Name`, `Path`, `Regex`) plus a wizard with live preview, wildcard help, file/folder pickers, and one-click presets (`.git`, `node_modules`, `__pycache__`, …).
- **Ignore packs** — browse the [github/gitignore](https://github.com/github/gitignore) template database (~250 templates: Python, Node, Rust, IDEs, OSes, …) with search-as-you-type, preview each template converted to Unison syntax, and insert it in one click; templates are cached for a week so it also works offline (negations `!` and `a/**/b` globs are skipped and reported, since `-ignore` can't express them).
- **Batch actions** — smart toolbar buttons that act on the checked selection, or on everything when nothing is selected; select/deselect all; stop all. Keyboard shortcuts: add folder (`Ctrl+N`), settings (`Ctrl+,`), sync all (`Ctrl+Shift+S`), stop all (`Ctrl+.`), quit (`Ctrl+Q`).
- **Host key changes** — detects the classic `Host key verification failed` after a server rebuild and offers to clean the stale `known_hosts` entry (`ssh-keygen -R`) and retry, with an explicit MITM warning.
- **Password or key auth** — SSH keys by default; optional password auth via `sshpass` (passed through the `SSHPASS` environment variable, never on the command line).
- **Live log** — every line tagged with the pair it came from (colour-coded) and translated out of unison's jargon: `[END] copying x` reads *Copied x*, held deletions read *Held back deletion of …*. Filter by pair, by severity (all / warnings and errors / errors only), or by substring. The ~600-character unison command line is summarised to one readable line; the full argv is on the card's ⋯ menu.

## Requirements

| Dependency | Where | Notes |
|---|---|---|
| Python ≥ 3.10 | local | with `pip` |
| [Unison](https://github.com/bcpierce00/unison) | local **and** remote | protocol-compatible versions on both sides |
| `unison-fsmonitor` | local and remote | optional — enables instant watch; without it the app polls every 30 s |
| `sshpass` | local | optional — only for password authentication |

```bash
# Fedora
sudo dnf install unison sshpass

# Debian/Ubuntu
sudo apt install unison sshpass
# Note: Debian's unison package may not ship unison-fsmonitor; verify with:
command -v unison-fsmonitor
```

## Installation

```bash
git clone https://github.com/<you>/UnisonMaster.git
cd UnisonMaster
./run.sh
```

`run.sh` creates a virtual environment on first run, installs the package, and launches the app. Alternatively, do it manually:

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/unisonmaster          # or: .venv/bin/python -m unisonmaster
```

## Usage

1. **Add folder** — pick the local folder, enter the SSH host, port, user, and remote path. Leave the password empty to use your SSH key (recommended). If `unison` lives outside the remote's non-interactive `PATH`, set its full path in *Remote unison*.
2. **Sync** — run a one-shot synchronization for that pair.
3. **Watch** — toggle continuous sync. The button stays green while the daemon is active; it survives connection drops and can be stopped by clicking again.
4. **Ignores** — edit exclusion patterns by hand or through the wizard.
5. Use the toolbar to sync/watch **all** pairs or just the **checked** ones, and **Stop all** to shut everything down.

### How the Unison command is built

This is what actually runs. The log shows a one-line summary instead; use *Copy full command* in a card's ⋯ menu to get the real argv on your clipboard.

```
unison <local> ssh://<user>@<host>:<port>/<remote> \
    -batch -auto -prefer newer -times \
    -sshargs "-o StrictHostKeyChecking=accept-new
              -o ControlMaster=auto -o ControlPath=<runtime>/um-%C -o ControlPersist=600
              -o ServerAliveInterval=10 -o ServerAliveCountMax=3
              [-o Ciphers=^aes128-gcm@openssh.com,aes256-gcm@openssh.com]
              [-o Compression=yes]" \
    -maxthreads <N> \
    [-copythreshold <KB>] \
    [-servercmd <remote unison>] \
    [-ignore <pattern> ...] \
    [-repeat watch | -repeat 30]
```

ControlMaster sockets live in `$XDG_RUNTIME_DIR/unisonmaster` (fallback: `~/.config/UnisonMaster/sockets`). The bracketed options come from the *Settings* dialog.

## Configuration

Everything lives in `~/.config/UnisonMaster/`:

| File | Contents |
|---|---|
| `profiles.json` | folder pairs (local path, host, user, port, ignores, …) — chmod `600`, since it may contain passwords |
| `settings.json` | global transfer settings (compression, ciphers, parallel transfers, large-file resume) — created the first time you save the *Settings* dialog; until then built-in defaults apply |
| `check.svg` | generated stylesheet asset, not user configuration |
| `gitignore/` | cached github/gitignore catalog and templates for the ignore packs (refreshed weekly, works offline once populated) |

Outside that directory: Unison keeps its own replica state in `~/.unison/`, and the temporary SSH ControlMaster sockets go to `$XDG_RUNTIME_DIR/unisonmaster/` (fallback: `~/.config/UnisonMaster/sockets/`).

> **Security note:** prefer SSH key authentication and leave the password field empty. Stored passwords are kept in plain text in the config file, readable only by your user.

## Development

```bash
.venv/bin/pip install -e .        # editable install
.venv/bin/python -m unisonmaster  # run from source
.venv/bin/python -m pytest        # run the test suite (headless)
```

Project layout (src layout, no dependencies beyond PySide6):

```
src/unisonmaster/
├── app.py          # QApplication bootstrap
├── config.py       # config paths, profile persistence, generated assets
├── style.py        # dark theme (QSS)
├── unison_cmd.py   # shared unison/ssh command builders (roots, flags, sshpass)
├── dialogs.py      # ProfileDialog, IgnoresDialog
├── wizard.py       # IgnoreWizardDialog + IgnorePacksDialog (ignore builders)
├── gitignore_db.py # github/gitignore catalog: fetch, cache, convert to Unison
├── conflicts.py    # ConflictsDialog — scan, list and resolve conflicts
├── profile_row.py  # ProfileRow card — owns the unison QProcess + watch supervisor
├── main_window.py  # MainWindow — toolbar, pair list, log console, progress status bar
└── __main__.py     # python -m unisonmaster
```

## License

MIT
