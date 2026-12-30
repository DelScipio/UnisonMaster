"""Checks on a folder pair before it is used: mistakes in the form, risky
choices, Git repositories inside, and a test of the connection. The dialogs
render the answers; nothing here has a widget."""

import os
import posixpath
import re
import shlex
import time

from . import config
from .log_model import fatal_reason, offline_reason

# ---------- the form ----------

_SYSTEM_DIRS = {"/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib64", "/proc",
                "/run", "/sbin", "/sys", "/usr", "/var"}
_THIS_HOST = ("localhost", "127.0.0.1", "[::1]")

# folder at the top of a cloud account for what syncs overwrite or delete
BACKUPS = "UnisonMaster backups"


def overlap(a: str, b: str) -> bool:
    """Same folder, or one inside the other."""
    a, b = posixpath.normpath(a), posixpath.normpath(b)
    if posixpath.isabs(a) != posixpath.isabs(b):
        return False  # a path relative to the remote home: cannot tell
    return a == b or posixpath.commonpath([a, b]) in (a, b)


def _check_server(profile: dict) -> list[str]:
    host, user, remote = (profile[k] for k in ("host", "user", "remote"))
    errors: list[str] = []
    if not host:
        errors.append("Enter the SSH host.")
    elif re.search(r"[\s@/]", host) or host.startswith("-"):
        errors.append("The SSH host is just a name or address, such as server.example.com. "
                      "The user, port and folder have their own fields.")
    elif ":" in host and not re.fullmatch(r"\[[0-9A-Fa-f:.%\w]+\]", host):
        errors.append("Put the port in its own field (and an IPv6 address in [brackets]).")
    if not user:
        errors.append("Enter the SSH user.")
    elif re.search(r"[\s@:/]", user) or user.startswith("-"):
        errors.append("The SSH user cannot contain spaces, @, : or /.")
    if not remote:
        errors.append("Enter the remote folder.")
    elif remote.startswith("~") or "://" in remote:
        errors.append("The remote folder is a path on the server, such as /srv/data, or "
                      "Documents/data inside the user's home there.")
    return errors


def _check_cloud(profile: dict) -> list[str]:
    remote = posixpath.normpath(profile["remote"])
    errors: list[str] = []
    if not profile["cloud"]:
        errors.append("Sign in to the account first.")
    if not profile["remote"] or remote in (".", "..") or remote.startswith("../"):
        # the backups go beside it, and rclone refuses them inside
        errors.append("Enter a folder in the cloud, such as Documents/Work. The whole "
                      "account cannot be synced.")
    elif overlap(remote, BACKUPS):
        errors.append(f"“{BACKUPS}” is where UnisonMaster keeps replaced files. "
                      "Pick another folder.")
    if profile["local"] and overlap(profile["local"], str(config.CONFIG_DIR)):
        errors.append(f"{profile['local']} contains UnisonMaster's own files "
                      f"({config.CONFIG_DIR}). Pick a folder inside it.")
    return errors


def _place(profile: dict) -> tuple:
    """Which server or account: folders of different ones never overlap."""
    return ("cloud", profile["cloud"]) if "cloud" in profile else (
        profile["host"], profile["port"])


def check_pair(profile: dict, others: list[dict]) -> tuple[list[str], list[str]]:
    """(errors, warnings) about a pair as typed; others are the existing ones.
    An error makes the pair unusable, a warning needs a deliberate yes."""
    local, remote = profile["local"], profile["remote"]
    errors: list[str] = []
    if not local:
        errors.append("Choose the local folder.")
    elif not os.path.isabs(local):
        errors.append("The local folder must be a full path, starting with /.")
    elif os.path.exists(local) and not os.path.isdir(local):
        errors.append(f"{local} is a file, not a folder.")
    elif os.path.isdir(local) and not os.access(local, os.R_OK | os.X_OK):
        errors.append(f"You are not allowed to read {local}.")
    if "cloud" in profile:
        errors += _check_cloud(profile)
        where = profile["cloud"]
    else:
        errors += _check_server(profile)
        where = profile["host"]
    if errors:
        return errors, []

    sides = [(local, "this computer")]
    if "cloud" not in profile:  # there, /etc is a folder like any other
        sides.append((remote, where))
    for path, whose in sides:
        path = posixpath.normpath(path)
        if path in _SYSTEM_DIRS or path.startswith(("/proc/", "/sys/", "/dev/")):
            errors.append(f"{path} belongs to the system of {whose}. Syncing it can make "
                          "that computer unusable; pick a folder with your own files.")
    if where in _THIS_HOST and profile.get("port") == 22 and overlap(local, remote):
        errors.append("Both sides are the same folder on this computer.")

    warnings: list[str] = []
    for other in others:
        if _place(other) != _place(profile):
            continue
        if not overlap(remote, other["remote"]):
            continue
        name = other.get("name") or other["local"]
        if (posixpath.normpath(local) == posixpath.normpath(other["local"])
                and posixpath.normpath(remote) == posixpath.normpath(other["remote"])):
            errors.append(f"The pair “{name}” already syncs these two folders.")
        else:
            warnings.append(
                f"The remote folder overlaps with the one of “{name}”, so two syncs would "
                "work on the same files at the same time.")

    if overlap(local, os.path.expanduser("~")) and not local.startswith(
            os.path.expanduser("~") + "/"):
        warnings.append(
            f"{local} contains your whole home folder: programs, caches, passwords and "
            "Unison's own files would be synced too. A folder inside it is safer.")
    if posixpath.normpath(remote) == ".":
        warnings.append(f"This is the whole home folder of {profile['user']} on {where}.")
    return errors, warnings


# ---------- ignore presets ----------

# Leftovers any tool can recreate. Deliberately not here: build, dist, lib,
# *.log, .env, databases — real projects keep source or data under them.
CODE_PRESET = [
    "Name node_modules", "Name {.venv*,venv}", "Name __pycache__", "Name *.pyc",
    "Name .mypy_cache", "Name .pytest_cache", "Name .ruff_cache", "Name .cache",
    "Name .tox", "Name .nox", "Name .ipynb_checkpoints", "Name *.egg-info",
    "Name .gradle", "Name .pio", "Name .vite", "Name .next", "Name .turbo",
    "Name {.DS_Store,Thumbs.db}",
    # what Git holds only while a command runs; history itself is synced
    r"Regex (.*/)?\.git/(.*/)?[^/]*\.lock",
    r"Regex (.*/)?\.git/objects/(.*/)?tmp_[^/]*",
]

# Records of extra checkouts: absolute paths that exist on one computer only.
# "git worktree prune" on the other one deletes them, and that would sync back.
GIT_WORKTREES = [r"Regex (.*/)?\.git/worktrees", r"Regex (.*/)?\.claude/worktrees"]

_KEYWORD_RE = re.compile(r"^(?:Name|Path|BelowPath|Regex)\s+\S")


def bad_patterns(patterns: list[str]) -> list[str]:
    """Lines without a keyword: Unison refuses them, and with them the sync."""
    return [p for p in patterns if not _KEYWORD_RE.match(p)]


def find_git_repos(root: str, seconds: float = 0.5) -> list[str]:
    """Git repositories under root, as relative paths, nearest first.
    shortcut: gives up after `seconds` and 4 levels, so a huge tree may list
    only some; scan in a thread if a complete list is ever needed."""
    found: list[str] = []
    deadline = time.monotonic() + seconds
    level = [root]
    for _depth in range(4):
        deeper: list[str] = []
        for folder in level:
            if time.monotonic() > deadline:
                return found
            if os.path.exists(os.path.join(folder, ".git")):
                found.append(os.path.relpath(folder, root))
                continue
            try:
                with os.scandir(folder) as entries:
                    deeper += sorted(
                        e.path for e in entries
                        if e.is_dir(follow_symlinks=False)
                        and not e.name.startswith(".") and e.name != "node_modules")
            except OSError:
                continue
        level = deeper
    return found


def git_summary(repos: list[str]) -> str:
    n = len(repos)
    names = ", ".join("this folder itself" if r == "." else r for r in repos[:3])
    more = f" and {n - 3} more" if n > 3 else ""
    return (f"This pair contains {n} Git repositor{'ies' if n != 1 else 'y'}: "
            f"{names}{more}.")


# ---------- connection test ----------


def probe_command(profile: dict) -> str:
    """Shell command for the server. Uses nothing but shell built-ins and
    unison itself: the account may be locked down to just those."""
    unison = profile.get("servercmd") or "unison"  # unquoted, as unison runs it
    folder = shlex.quote(profile["remote"].rstrip("/") or "/")
    script = f"""\
echo um-login
if v=$({unison} -version 2>&1); then echo "um-unison $v"; else echo um-nounison; fi
w=$(command -v {unison})
if command -v unison-fsmonitor >/dev/null || [ -x "${{w%/*}}/unison-fsmonitor" ]
then echo um-fsmonitor; fi
f={folder}
if [ -d "$f" ]; then
  if [ -w "$f" ]; then echo um-folder-ok; else echo um-folder-readonly; fi
elif [ -e "$f" ]; then echo um-folder-file
else
  case $f in */*) p=${{f%/*}};; *) p=.;; esac
  if [ -d "${{p:-/}}" ] && [ -w "${{p:-/}}" ]; then echo um-folder-new; else echo um-folder-missing; fi
fi
"""
    return f"sh -c {shlex.quote(script)}"


def _version(text: str) -> tuple[int, int] | None:
    m = re.search(r"unison version (\d+)\.(\d+)", text)
    return (int(m.group(1)), int(m.group(2))) if m else None


def read_probe(out: str, profile: dict, local_version: str, local_fsmonitor: bool
               ) -> list[tuple[str, str]]:
    """What the probe found, as (level, sentence) with log_model's levels."""
    host = profile["host"]
    if "um-login" not in out:
        reason = fatal_reason(out, profile, connected=False)
        offline = next(filter(None, map(offline_reason, out.splitlines())), None)
        if not reason and offline:
            reason = f"{host} is offline or out of reach ({offline})."
        if not reason and "Host key verification failed" in out:
            reason = (f"The identity of {host} changed since the last connection. "
                      "Run a sync: it offers to accept the new one.")
        return [("error", reason or f"The test could not run on {host}: "
                                    f"{out.strip() or 'no answer'}")]
    found = [("ok", f"Logged in to {host} as {profile['user']}.")]

    here, there = _version(local_version), _version(out)
    if here is None:
        found.append(("error", "Unison is not installed on this computer."))
    if there is None:
        found.append(("error", f"Unison was not found on {host}. Install it there, or set "
                               "its full path in “Remote unison”."))
    if here and there:
        versions = f"{here[0]}.{here[1]} here, {there[0]}.{there[1]} on {host}"
        # since 2.52 different versions understand each other
        if here == there or min(here, there) >= (2, 52):
            found.append(("ok", f"Unison works on both sides ({versions})."))
        else:
            found.append(("error", f"These Unison versions cannot work together ({versions}). "
                                   "Install 2.52 or newer on both."))
        missing = [w for w, ok in (("this computer", local_fsmonitor),
                                   (host, "um-fsmonitor" in out)) if not ok]
        if missing:
            found.append(("warn", f"unison-fsmonitor is missing on {' and '.join(missing)}: "
                                  "Watch will check every 30 s instead of instantly."))
        else:
            found.append(("ok", "Watch can react instantly."))

    folder = profile["remote"]
    found.append({
        "ok": ("ok", f"{folder} exists and can be written."),
        "new": ("warn", f"{folder} does not exist yet. The first sync creates it."),
        "file": ("error", f"{folder} is a file, not a folder."),
        "readonly": (
            ("ok", f"{folder} exists and can be read.")
            if profile.get("direction") == "to_local" else
            ("error", f"{profile['user']} is not allowed to write in {folder}.")),
        "missing": ("error", f"{folder} does not exist, and neither does the folder it "
                             "would be in (or it cannot be written). Check the path."),
    }.get(m.group(1) if (m := re.search(r"um-folder-(\w+)", out)) else "",
          ("error", f"Could not check {folder}.")))
    return found
