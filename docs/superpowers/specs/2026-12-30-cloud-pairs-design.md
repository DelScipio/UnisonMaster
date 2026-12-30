# Cloud pairs: Google Drive and OneDrive through rclone

**Why.** Keep SSH and cloud folders in one app, with the same ignores, deletion
guard and cards. UnisonMaster signs in by itself: no account in Alto is needed.
Alto only served as the reference for how each service is set up.

## Behaviour

- *Add folder ▸ Sync with* offers a server, each connected account, *Connect
  Google Drive…* and *Connect OneDrive…*. Signing in happens in the browser.
- **Two-way** is `rclone bisync`. The first run compares everything: files on one
  side are copied; of two different versions the newer wins.
- **Deletion guard**: a dry run comes first. If it would delete anything, nothing
  syncs until the user applies the deletions or brings the files back. It is all
  or nothing, unlike the per-file guard of SSH pairs.
- **Conflicts**: both versions stay, as `x.conflict1` and `x.conflict2`.
- **One-way** is `rclone copy`: deletes nothing.
- **Backups**: whatever a run overwrites or deletes moves to
  `UnisonMaster backups/` in the cloud or `~/.config/UnisonMaster/rclone/backups/`
  here. Never cleaned up automatically.
- **Watch** checks every 5 minutes; rclone cannot wait for changes.
- **Ignores** stay in Unison syntax and are translated. One that cannot be
  translated stops the pair, since skipping it could upload a private file.
- A pair does not start while Alto actively syncs an overlapping local folder.

## Approaches

1. **rclone bisync, supervised by a subclass of `SyncEngine`** (chosen): the
   two-way logic is rclone's, the supervision is what SSH pairs already have.
2. Own planner over `rclone lsjson`, as Alto does: per-file decisions, but a new
   sync algorithm to get wrong with real files.
3. Unison over `rclone mount`: Unison is slow and unsafe on such mounts.

## Decisions

- A cloud profile has `cloud` (account name) instead of host, port, user and
  password. Older versions skip and keep it.
- Accounts live in our own `rclone/rclone.conf`, never in the user's.
- rclone comes from `PATH`, else the copy Alto ships.
- Alto's OAuth client is not reused: it identifies Alto to Google and Microsoft.
  rclone's shared one is the default. Google is retiring rclone's during 2026, so
  the form takes an own client ID.

## Not included

Google Docs/Sheets (not real files), shared drives and SharePoint, a folder
browser, symlinks, other providers, bandwidth settings.
