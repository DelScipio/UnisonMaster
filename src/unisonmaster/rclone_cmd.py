"""Shared helpers for cloud pairs: accounts, rclone command lines, and what
its log lines and failures mean. No Qt here; see cloud_engine.py for the runs
and cloud_signin.py for the browser sign-in.

Checked with rclone 1.75.2. A two-way pair is `rclone bisync`, which keeps a
listing of each side from the last run and compares against it.
"""

import configparser
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from . import config
from .pair_check import BACKUPS, overlap
from .unison_cmd import BACKUP_PREFIX, DIRECTIONS, direction, roots

# account type → (name shown, options), the same options Alto uses
PROVIDERS = {
    "drive": ("Google Drive", {"scope": "drive"}),
    # without it Microsoft asks for access to every SharePoint site
    "onedrive": ("OneDrive", {"disable_site_permission": "true"}),
}

# Alto ships its own rclone; /run/host is the real system seen from a container
_ALTO_RCLONE = ("/usr/lib/alto/resources/bin/rclone",
                "/run/host/usr/lib/alto/resources/bin/rclone")


def find_rclone() -> str:
    return shutil.which("rclone") or next(
        (p for p in _ALTO_RCLONE if os.access(p, os.X_OK)), "")


# ---------- accounts ----------

def config_file() -> Path:
    """Our own, so nothing here can disturb the user's other rclone remotes."""
    return config.CONFIG_DIR / "rclone" / "rclone.conf"


def _read_accounts() -> configparser.RawConfigParser:
    parser = configparser.RawConfigParser()
    try:
        parser.read(config_file(), encoding="utf-8")
    except configparser.Error:
        parser.clear()
    return parser


def accounts() -> dict[str, str]:
    """{name: type} of the accounts that finished signing in."""
    parser = _read_accounts()
    return {name: parser[name].get("type", "") for name in parser.sections()
            if parser[name].get("token")}


def new_account_name(kind: str) -> str:
    taken, label = accounts(), PROVIDERS[kind][0]
    name, n = label, 1
    while name in taken:
        n += 1
        name = f"{label} {n}"
    return name


def save_account(name: str, kind: str, client_id: str = "", client_secret: str = "") -> None:
    """Describe an account, keeping the token of one that signs in again. The
    secret goes through the file and never through a command line."""
    parser = _read_accounts()
    if not parser.has_section(name):
        parser.add_section(name)
    options = {"type": kind, **PROVIDERS[kind][1]}
    if client_id:
        options.update(client_id=client_id, client_secret=client_secret)
    parser[name].update(options)
    text = io.StringIO()
    parser.write(text)
    path = config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    config._atomic_write_text(path, text.getvalue(), mode=0o600)


def answer(option: dict) -> str:
    """Our reply to one question of `rclone config update --non-interactive`."""
    if option["Name"] == "config_shared_client_id":
        return "true"  # the form already recommends an own one
    if option["Name"] == "config_driveid":
        # SharePoint libraries start with b!; the first other is the user's own
        for example in option.get("Examples") or []:
            if not example["Value"].startswith("b!"):
                return example["Value"]
    return option.get("DefaultStr", "")


# ---------- ignores ----------

def to_filters(patterns: list[str]) -> list[str]:
    """Unison ignore patterns as rclone filter rules. Raises ValueError for one
    with no equivalent: leaving it out would upload what the user kept back.
    shortcut: * and ? also match names starting with a dot, unlike in Unison;
    spell out the dot rule if someone relies on it."""
    rules: list[str] = []
    for pattern in patterns:
        kind, _, glob = pattern.partition(" ")
        glob = glob.strip()
        if kind == "Name":
            rule = glob
        elif kind in ("Path", "BelowPath"):
            rule = "/" + glob.strip("/")
        elif kind == "Regex" and "{{" not in glob and "}}" not in glob and _compiles(glob):
            rule = "/{{(?:" + glob + ")}}"
        else:
            raise ValueError(f"The ignore pattern “{pattern}” cannot be used with a cloud "
                             "account. Change it in Ignores.")
        rules += [f"- {rule}", f"- {rule}/**"]
    return rules


def _compiles(regex: str) -> bool:
    try:
        re.compile(regex)
    except re.error:
        return False
    return True


# ---------- command lines ----------

def state_dir(profile: dict) -> Path:
    """Where rclone remembers the last sync of this pair of folders."""
    key = hashlib.sha256("\n".join(roots(profile)).encode()).hexdigest()[:16]
    return config.CONFIG_DIR / "rclone" / "state" / key


def needs_resync(profile: dict) -> bool:
    """No usable record of an earlier sync: rclone has to compare everything.
    It refuses to go on from the record of an empty folder."""
    _filters_file(profile)  # changed ignores void the record
    listings = list(state_dir(profile).glob("*.path1.lst"))
    return not any(line.strip() and not line.startswith("#")
                   for path in listings
                   for line in path.read_text(encoding="utf-8").splitlines())


def _filters_file(profile: dict) -> Path:
    """The pair's ignores on disk. Changing them voids the earlier record: a
    file no longer listed would pass for a deleted one."""
    path = state_dir(profile) / "filters.txt"
    text = "\n".join(to_filters([
        *profile.get("ignores", []), f"Name {BACKUP_PREFIX}*", "Name .unison.*.unison.tmp",
    ])) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        for listing in path.parent.glob("*.lst*"):
            listing.unlink()
        config._atomic_write_text(path, text)
    return path


def prepare(profile: dict, step: str, lost: str = "", rels: list[str] = ()) -> list[str]:
    """The argv of one step, after writing the files it refers to:

    mkdir    create the cloud folder; bisync fails without it
    resync   compare everything and copy what is missing, deleting nothing
    check    say what a sync would do
    sync     two-way sync; gives up if most files of a side were deleted
    apply    the same, once the user has agreed to the deletions
    back     bring rels back to the side ("local" or "remote") that lost them
    copy     one-way copy
    """
    local, cloud = roots(profile)
    common = ["--config", str(config_file()), "--color", "NEVER", "--use-json-log", "-v",
              "--stats", "1s", "--retries", "1"]
    if step == "mkdir":
        return ["mkdir", cloud, *common]
    if step == "back":
        listed = state_dir(profile) / "back.txt"
        listed.parent.mkdir(parents=True, exist_ok=True)
        config._atomic_write_text(listed, "".join(f"{rel}\n" for rel in rels))
        # what was created there again since then is newer work: left alone
        return ["copy", *((cloud, local) if lost == "local" else (local, cloud)),
                "--files-from-raw", str(listed), "--ignore-existing", *common,
                "--drive-skip-gdocs", "--skip-links"]
    common += ["--filter-from", str(_filters_file(profile)),
               "--drive-skip-gdocs", "--skip-links"]
    # a folder per run, or a second change would replace the first backup
    folder = (f"{os.path.basename(profile['local'].rstrip('/'))}/"
              f"{datetime.now():%Y-%m-%d %H%M%S}")
    local_backup = str(config.CONFIG_DIR / "rclone" / "backups" / folder)
    cloud_backup = f"{profile['cloud']}:{BACKUPS}/{folder}"
    if step == "copy":
        source, target, backup = local, cloud, cloud_backup
        if direction(profile) == "to_local":
            source, target, backup = cloud, local, local_backup
        return ["copy", source, target, "--backup-dir", backup, *common]
    return ["bisync", local, cloud, *{
        "resync": ["--resync", "--resync-mode", "newer"],
        "check": ["--dry-run", "--force"],
        "sync": [],
        "apply": ["--force"],
    }[step], "--workdir", str(state_dir(profile)),
        "--backup-dir1", local_backup, "--backup-dir2", cloud_backup,
        "--conflict-resolve", "none", "--suffix-keep-extension",
        "--resilient", "--recover", "--max-lock", "2m", *common]


# ---------- before starting ----------

def alto_databases() -> list[Path]:
    homes = {os.path.expanduser("~"), os.environ.get("DISTROBOX_HOST_HOME", "")} - {""}
    return [path for home in homes
            if (path := Path(home) / ".config" / "alto" / "alto.db").exists()]


def _alto_folder(local: str) -> str | None:
    """The folder Alto keeps in sync that overlaps with local, if any."""
    for path in alto_databases():
        try:
            with closing(sqlite3.connect(
                    f"{path.as_uri()}?mode=ro", uri=True, timeout=1)) as db:
                for (folder,) in db.execute("select local_path from folders where paused = 0"):
                    if overlap(local, folder):
                        return folder
        except sqlite3.Error:
            continue  # another version of Alto: nothing we can tell
    return None


def preflight(profile: dict) -> str | None:
    """What makes starting this cloud pair pointless or unsafe, in plain words."""
    if not find_rclone():
        return ("Cloud pairs need the 'rclone' program, which is not installed on this "
                "computer. Install the 'rclone' package and try again.")
    if not os.path.isdir(profile["local"]):
        return (f"The local folder {profile['local']} does not exist. If it is on another "
                "drive, connect it first. Nothing was synced.")
    if direction(profile) not in DIRECTIONS:
        return (f"This pair syncs in a way this version does not know "
                f"(“{direction(profile)}”). Edit it, or update UnisonMaster.")
    if profile["cloud"] not in accounts():
        return f"{profile['cloud']} is not signed in. Edit the pair and sign in."
    try:
        to_filters(profile.get("ignores", []))
    except ValueError as exc:
        return str(exc)
    folder = _alto_folder(profile["local"])
    if folder:
        return (f"Alto is already syncing {folder}. Two programs on the same files can undo "
                "each other's work: pause or remove that folder in Alto, then try again.")
    return None


# ---------- log lines ----------

_BISYNC_RE = re.compile(
    r"^- (?:Path([12])|WARNING)\s+"
    r"(File was deleted|Queue delete|New or changed in both paths)\s+- (.+)$")


def _size(count: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if count < 1024:
            break
        count /= 1024
    else:
        unit = "TiB"
    return f"{count:.1f} {unit}"


def read_line(line: str) -> tuple | None:
    """What one line of rclone's log says; None when it is of no interest.

    ("log", level, message)      for the user
    ("stats", items done, (percent, detail) or None)
    ("deleted", side, path)      side ("local"/"remote") lost path
    ("queued", side, full path)  that deletion would reach the other side
    ("conflict", "", path)       changed on both sides
    ("unchanged", "", "")        nothing to do
    ("error", "", text)          something failed; the exit code tells if it matters
    """
    try:
        entry = json.loads(line)
        message, level = entry["msg"].strip(), entry["level"]
    except (ValueError, KeyError, TypeError):
        return ("error", "", line.strip()) if line.strip() else None
    if stats := entry.get("stats"):
        total, progress = stats["totalBytes"], None
        if total:
            eta = stats.get("eta")
            detail = f"{_size(stats['bytes'])} of {_size(total)} {_size(stats['speed'])}/s"
            if eta is not None:
                detail += f" {timedelta(seconds=eta)} ETA"
            progress = (min(stats["bytes"] * 100 // total, 100), detail)
        return ("stats", stats["transfers"] + stats["deletes"], progress)
    path = entry.get("object")
    if level in ("error", "critical"):
        return ("error", "", f"{path}: {message}" if path else message)
    if m := _BISYNC_RE.match(message):
        path_no, what, target = m.groups()
        if what == "File was deleted":
            return ("deleted", "local" if path_no == "1" else "remote", target)
        if what == "Queue delete":
            return ("queued", "local" if path_no == "2" else "remote", target)
        return ("conflict", "", target)
    if message == "No changes found":
        return ("unchanged", "", "")
    if path and message.startswith("Copied"):
        return ("log", "ok", f"Copied {path}")
    if path and message == "Moved into backup dir":
        return ("log", "warn", f"Moved to the backups: {path}")
    return None


# ---------- why a run died ----------

_OFFLINE_RE = re.compile(
    r"dial tcp|no such host|network is unreachable|i/o timeout|TLS handshake timeout|"
    r"connection re(?:fused|set)|context deadline exceeded")
_SIGN_IN_RE = re.compile(
    r"invalid_grant|empty token found|didn't find section in config|unauthorized_client|"
    r"invalid_client|deleted_client|disabled_client|token expired")


def failure(text: str, profile: dict) -> tuple[str, str]:
    """(kind, explanation) of a failed run: "offline" is worth retrying, "fix"
    needs the user, "empty" is a side without files, "" is anything else."""
    name = profile["cloud"]
    # first: a token that could not be renewed for lack of network says both
    if _OFFLINE_RE.search(text):
        return "offline", "no connection"
    if _SIGN_IN_RE.search(text):
        return "fix", (f"{name} no longer accepts the saved sign-in. Edit the pair and press "
                       "“Sign in again”.")
    if "mpty current Path" in text:
        side = "This computer's folder" if "mpty current Path1" in text else f"The {name} folder"
        return "empty", (f"{side} has no files left, so nothing was synced. If that is a "
                         "mistake, the files can be copied back.")
    if "too many deletes" in text:
        return "fix", ("More than half of the files were deleted on one side, so nothing was "
                       "synced. Turn on “Confirm deletions” in Settings to review them.")
    if "unknown flag" in text:
        return "fix", "This rclone is too old for cloud pairs. Install version 1.66 or newer."
    return "", ""


# ---------- connection test ----------

def test_args(profile: dict) -> list[str]:
    """Look at the pair's folder in the cloud without changing anything."""
    return ["lsf", roots(profile)[1], "--max-depth", "1", "--config", str(config_file()),
            "--color", "NEVER", "--retries", "1", "--low-level-retries", "2"]


def read_test(code: int, out: str, profile: dict) -> list[tuple[str, str]]:
    """(level, text) lines about a run of test_args(), as pair_check.read_probe."""
    signed_in = ("ok", f"Signed in to {profile['cloud']}.")
    if code == 0:
        return [signed_in, ("ok", "The folder exists.")]
    if "directory not found" in out:
        if direction(profile) == "to_local":
            return [signed_in, ("error", f"There is no folder {profile['remote']} to copy from.")]
        return [signed_in, ("warn", f"{profile['remote']} does not exist yet. It will be created.")]
    kind, why = failure(out, profile)
    if kind == "offline":
        why = f"{profile['cloud']} cannot be reached: {why}."
    lines = out.strip().splitlines()
    return [("error", why or (lines[-1] if lines else "No answer in time."))]
