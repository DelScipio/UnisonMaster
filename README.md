# UnisonMaster

> A minimal, dark-themed desktop GUI for keeping local folders in sync with a remote server over SSH, powered by [Unison](https://github.com/bcpierce00/unison), or with Google Drive and OneDrive, powered by [rclone](https://rclone.org).

Built with Python and PySide6. Add folder pairs, sync them on demand, or keep them continuously in sync with a supervised daemon-style watch mode.

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Qt](https://img.shields.io/badge/GUI-PySide6-41cd52)
![Platform](https://img.shields.io/badge/platform-Linux-lightgrey)
![License](https://img.shields.io/badge/license-MIT-green)

## Features

- **Folder pairs** — local folder ⇄ `ssh://user@host:port/path`, managed as compact cards with a per-pair name, a state icon and colour stripe, and actions on the title line. Ignores, conflicts and edit are icon buttons; *Open local folder*, *Copy full command* and *Remove pair* live in the ⋯ menu.
- **Google Drive and OneDrive** — pairs that sync with a cloud account instead of a server. See [Cloud pairs](#cloud-pairs).
- **One-shot sync** — batch mode, no prompts; the button becomes *Stop* while it runs. Files changed on both sides are never overwritten: they are skipped and counted on the card until you pick a version in *Conflicts*.
- **Direction** — each pair is two-way (default), *this computer → server*, or *server → this computer*. See [One-way pairs](#one-way-pairs).
- **Deletion guard** — a file deleted on one side is not deleted on the other until you confirm it; the card shows how many are waiting, and you can restore them instead. If a whole side turns up empty the sync stops and asks.
- **Watch mode (daemon)** — continuous sync via `unison -repeat watch`, supervised:
  - starts by itself when the app opens, if the pair says so (*Edit ▸ Start watching when UnisonMaster opens*, off by default);
  - a server that is off or out of reach is shown as *Offline*, logged once, and retried quietly until it answers;
  - auto-restarts with exponential backoff (5 s → 60 s) if the connection drops; problems only you can fix (login, missing Unison, wrong folder, bad ignore pattern) stop it with an explanation;
  - automatically falls back to 30-second polling when `unison-fsmonitor` is not available on either side, or the system has no inotify watchers left (raise `fs.inotify.max_user_instances` to get instant watching back).
- **Fast SSH** — all connections share one authenticated SSH master per host (`ControlMaster`/`ControlPersist`), so repeated syncs, watch restarts, and conflict scans skip the handshake (and the password with `sshpass`); keepalives (`ServerAliveInterval`) detect dead connections in ~30 s instead of hanging.
- **Settings** — deletion guard, *Keep syncing when the window is closed* (tray icon, or a minimised window where there is no tray; off by default), SSH compression for slow links, and number of parallel transfers up front; fast AES-GCM ciphers (with automatic fallback) and rsync-based resume for interrupted large files behind *Advanced*, which opens itself whenever something inside it is off its default.
- **One window** — starting the app again brings the running one to the front, so two copies never work on the same folders.
- **Test connection** — in the pair form: checks the login, Unison and its version on both sides, `unison-fsmonitor`, and whether the remote folder exists and can be written. It changes nothing and needs only a shell on the server.
- **Checked pairs** — the form refuses system folders and duplicate pairs, and asks before overlapping folders, your whole home folder, or a one-way copy.
- **Transfer progress** — unison's `%`/ETA output is parsed into a slim per-card progress bar plus a status bar at the bottom that cycles between all active syncs every few seconds; the log stays clean (files only, no progress spam or blank lines).
- **Conflict manager** — per-pair *Conflicts* button scans the pair without propagating anything, lists files changed on both sides with local/remote modification times (newest highlighted), and resolves each file — or all of them — in either direction (`local → remote` / `remote → local`). Files that differ only in date or permissions, typical of a first sync between two existing copies, can be settled in one go. The replaced version is kept on the side that had it, in that pair's own folder `~/.unison/backup-<name>-<id>` (the latest and up to 5 older ones per file, hidden files included), never next to the file, where it would break Git repositories.
- **Ignore patterns** — free-form editor in native Unison syntax (`Name`, `Path`, `BelowPath`, `Regex`) plus a wizard with live preview, wildcard help, file/folder pickers, and one-click patterns. *Add code preset* skips what tools can recreate (`node_modules`, virtual environments, caches) and is offered on every new pair; it leaves out `build`, `lib`, `.env` and databases on purpose, since projects keep real data there.
- **Git repositories** — synced whole, history included, but pointed out: use Git on one side at a time. *Skip worktree records* leaves out `.git/worktrees` and `.claude/worktrees`, whose paths are valid on one computer only.
- **Ignore packs** — browse the [github/gitignore](https://github.com/github/gitignore) template database (~250 templates: Python, Node, Rust, IDEs, OSes, …) with search-as-you-type, preview each template converted to Unison syntax, and insert it in one click; templates are cached for a week so it also works offline (negations `!` and `a/**/b` globs are skipped and reported, since `-ignore` can't express them). These templates are written for Git: many also skip `.env`, databases or `build`, so check them before inserting.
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
| [rclone](https://rclone.org) ≥ 1.66 | local | optional — only for cloud pairs; the copy that comes with [Alto](https://github.com/hwittenborn/alto) is used if there is no other |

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

1. **Add folder** — pick the local folder, enter the SSH host, port, user, and remote path. Leave the password empty to use your SSH key (recommended), and press *Test connection* before saving. If `unison` lives outside the remote's non-interactive `PATH`, set its full path in *Remote unison*.
2. **Sync** — run a one-shot synchronization for that pair.
3. **Watch** — toggle continuous sync. The button stays green while the daemon is active; it survives connection drops and can be stopped by clicking again.
4. **Conflicts** — when a card shows *N conflicts to settle*, pick which version to keep. A watch pauses while the dialog is open.
5. **Ignores** — edit exclusion patterns by hand or through the wizard.
6. Use the toolbar to sync/watch **all** pairs or just the **checked** ones, and **Stop all** to shut everything down, including what a dialog is running; a watch stays off until you start it again.

### One-way pairs

| | Two-way | One-way |
|---|---|---|
| New file on the source | copied | copied |
| New file on the target | copied back | left alone |
| File changed on the target | copied back | **overwritten** by the source; the latest version and up to 5 older ones are kept in `~/.unison/backup-<name>-<id>` on the target |
| File deleted on the source | held until you confirm (guard on) | stays on the target |
| File deleted on the target | held until you confirm (guard on) | copied again |

The source is never written to. A one-way copy never deletes, so it is not an exact mirror. Versions of UnisonMaster before this feature do not know it and would sync such a pair both ways.

### Cloud pairs

In *Add folder*, set *Sync with* to *Connect Google Drive…* or *Connect OneDrive…* and press *Sign in*; the browser opens, and the account is then there for other pairs too. The folder is a path inside the account, such as `Documents/Work`, and is created if it does not exist. The whole account cannot be synced.

> **Google Drive:** rclone's shared client ID, used by default, is being retired by Google during 2026. If signing in or syncing fails, [create your own](https://rclone.org/drive/#making-your-own-client-id) and enter it in the form.

What differs from a pair with a server:

- **Conflicts** — both versions are kept in the folder, as `name.conflict1.ext` (this computer) and `name.conflict2.ext` (the cloud). Rename the one you want and delete the other.
- **First sync** — of two different versions of a file, the newer wins. The same happens after changing the ignores, or if the record of the last sync is lost.
- **Deletion guard** — while deletions wait for your answer nothing else in the pair syncs, and they are applied or undone all together. A side that is suddenly empty never empties the other.
- **Backups** — everything a sync overwrites or deletes is moved to `UnisonMaster backups/` in the cloud account, or `~/.config/UnisonMaster/rclone/backups/` here. They are never cleaned up and count towards your storage.
- **Watch** — checks both sides every 5 minutes.
- **Not synced** — Google Docs, Sheets and Slides (they are not files), symbolic links and empty folders. Shared drives and SharePoint are not supported.
- **Settings** — the SSH, parallel transfer and large-file options do not apply.

A pair does not start while Alto is syncing the same folder; pause it there first. UnisonMaster does not use Alto's accounts.

### How the Unison command is built

This is what actually runs. The log shows a one-line summary instead; use *Copy full command* in a card's ⋯ menu to get the real argv on your clipboard.

```
unison <local> ssh://<user>@<host>:<port>/<remote> \
    -batch -auto \
    [-nodeletion <local> -nodeletion <remote>] \
    [-force <source> -nodeletion <both> -nocreation <source> -noupdate <source>
     -backup "Name *" -backup "Name .*" -backuploc central
     -backupdir .unison/backup-<name>-<id> -backupprefix ".unison.bak.$VERSION." -maxbackups 5] \
    -times \
    -sshargs "-o StrictHostKeyChecking=accept-new
              -o ControlMaster=auto -o ControlPath=<runtime>/um-%C -o ControlPersist=600
              -o ConnectTimeout=15
              -o ServerAliveInterval=10 -o ServerAliveCountMax=3
              [-o Ciphers=^aes128-gcm@openssh.com,aes256-gcm@openssh.com]
              [-o Compression=yes]" \
    -maxthreads <N> \
    [-copythreshold <KB>] \
    [-servercmd <remote unison>] \
    [-ignore <pattern> ...] \
    [-repeat watch | -repeat 30]
```

ControlMaster sockets live in `$XDG_RUNTIME_DIR/unisonmaster` (or `~/.config/UnisonMaster/sockets`, or `/tmp/unisonmaster-<uid>` where those folders cannot hold sockets). The bracketed options come from the *Settings* dialog and the pair; the `-force` group is the one-way copy.

## Configuration

Everything lives in `~/.config/UnisonMaster/`:

| File | Contents |
|---|---|
| `profiles.json` | folder pairs (local path, host, user, port, ignores, …) — chmod `600`, since it may contain passwords. Entries the app cannot use are kept, and a file that is damaged or was edited while the app ran is renamed to `profiles.json.kept-<date>` instead of overwritten |
| `settings.json` | global transfer settings (compression, ciphers, parallel transfers, large-file resume) — created the first time you save the *Settings* dialog; until then built-in defaults apply |
| `instance.lock`, `instance.sock` | single-instance lock and the socket that raises the running window |
| `rclone/` | cloud pairs: `rclone.conf` with the accounts and their access tokens (chmod `600`), `state/` with the record of the last sync, `backups/` |
| `check.svg` | generated stylesheet asset, not user configuration |
| `gitignore/` | cached github/gitignore catalog and templates for the ignore packs (refreshed weekly, works offline once populated) |

Outside that directory: Unison keeps its own replica state in `~/.unison/`, and the temporary SSH ControlMaster sockets go to `$XDG_RUNTIME_DIR/unisonmaster/` (or `~/.config/UnisonMaster/sockets/`, or `/tmp/unisonmaster-<uid>/`).

> **Security note:** prefer SSH key authentication and leave the password field empty. Stored passwords, and the access tokens of cloud accounts, are kept in plain text in the config files, readable only by your user.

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
├── rclone_cmd.py   # cloud accounts, rclone command lines, ignores and log lines
├── cloud_engine.py # CloudEngine — the sync engine of cloud pairs
├── cloud_signin.py # browser sign-in to a cloud account
├── pair_check.py   # form checks, code preset, Git detection, connection probe
├── dialogs.py      # ProfileDialog, IgnoresDialog, SettingsDialog
├── wizard.py       # IgnoreWizardDialog + IgnorePacksDialog (ignore builders)
├── gitignore_db.py # github/gitignore catalog: fetch, cache, convert to Unison
├── conflicts.py    # ConflictsDialog — scan, list and resolve conflicts
├── profile_row.py  # ProfileRow card — owns the unison QProcess + watch supervisor
├── main_window.py  # MainWindow — toolbar, pair list, log console, progress status bar
└── __main__.py     # python -m unisonmaster
```

## License

MIT
