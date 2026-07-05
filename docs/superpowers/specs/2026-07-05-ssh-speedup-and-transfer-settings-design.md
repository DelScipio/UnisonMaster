# SSH speed-up and global transfer settings — design

Date: 2026-07-05
Status: approved

## Goal

Make watch/sync start-up and reconnection near-instant, detect dropped
connections quickly, and offer global knobs to speed up file transfers.

## Part 1 — SSH multiplexing + keepalives (automatic, no UI)

Extend the `-sshargs` string built in `unison_cmd.common_args()` with:

- `-o ControlMaster=auto -o ControlPath=<dir>/um-%C -o ControlPersist=600`
  — the first connection to a host creates a shared master; every later
  unison start (Sync, Watch, supervisor restarts, conflict scans) reuses it
  and connects in milliseconds. With `sshpass`, the password is only needed
  when the master is created. The master lingers 10 minutes after last use.
- `-o ServerAliveInterval=10 -o ServerAliveCountMax=3` — a dead connection
  is detected in ~30 s instead of hanging for minutes, so the watch
  supervisor restarts much sooner. Fewer hangs also means fewer full
  rescans.

Socket directory: `$XDG_RUNTIME_DIR/unisonmaster` (per-user tmpfs, mode
0700), falling back to `~/.config/UnisonMaster/sockets`. `%C` is OpenSSH's
short connection hash, which keeps paths under the UNIX-socket length
limit.

Constraint: unison splits the `-sshargs` value on whitespace, so the
control path must not contain spaces (both candidate directories are
space-free in practice).

## Part 2 — Global transfer settings (Settings button in the toolbar)

New `SettingsDialog` (in `dialogs.py`), opened from a toolbar button.
Settings persist in `~/.config/UnisonMaster/settings.json` (separate from
`profiles.json`) and apply to **all** pairs the next time each unison
process starts.

| Setting | Default | Effect |
|---|---|---|
| SSH compression | off | `-o Compression=yes` — helps slow links, hurts fast LANs |
| Fast ciphers | on | `-o Ciphers=^aes128-gcm@openssh.com,aes256-gcm@openssh.com` — *prepends* AES-GCM to the client's default cipher list, so old servers still negotiate a fallback |
| Parallel transfers | 20 (unison default) | `-maxthreads N` |
| Resume large files | off | `-copythreshold <MB→KB>`; unison's default `copyprog` (`rsync --inplace --compress`) then handles files above the threshold and resumes interrupted transfers; requires rsync on both sides (tooltip warns) |
| Large-file threshold | 100 MB | spinbox, enabled only when resume is on |

`config.py` gains `DEFAULT_SETTINGS`, `load_settings()` (merges file over
defaults) and `save_settings()`. `unison_cmd.common_args()` reads the
settings on each call (tiny JSON, always fresh) so Sync, Watch and the
conflicts scanner inherit them with no other changes.

## Error handling

No new option is required for the connection to work; the Part 1 options
are standard OpenSSH (>10 years old). If a server rejects an option, the
failure surfaces in the log exactly as today. The `Ciphers` prepend syntax
(`^`) never removes fallback ciphers.

## Verification

Manual: start the app, confirm the logged `$ unison …` command includes the
new flags, and confirm a second Sync to the same host connects instantly
(shared master). Headless smoke test: build args with a temp HOME and
assert the expected flags are present.
