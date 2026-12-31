"""Shared helpers to build unison/ssh invocations from a profile."""

import glob
import hashlib
import os
import re
import shutil
import socket
import stat
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment

from .config import CONFIG_DIR, POLL_INTERVAL_SEC, load_settings

# Reserved prefix for versioned copies (see backup_args). Globally ignored, so
# the ones older versions left next to the files never re-sync.
BACKUP_PREFIX = ".unison.bak."

# prepended (^) to the client's default cipher list: AES-GCM is much faster
# than the default chacha20 on CPUs with AES-NI, and old servers still
# negotiate one of the untouched fallbacks
_FAST_CIPHERS = "^aes128-gcm@openssh.com,aes256-gcm@openssh.com"


def peer(profile: dict) -> str:
    """The name of the other side: the server, or the cloud account."""
    return profile.get("cloud") or profile["host"]


def roots(profile: dict) -> list[str]:
    """The two sides: local path and ssh:// remote, or rclone's account:path."""
    p = profile
    if "cloud" in p:
        return [p["local"], f"{p['cloud']}:{p['remote']}"]
    return [
        p["local"],
        f"ssh://{p['user']}@{p['host']}:{p['port']}/{p['remote']}",
    ]


def _holds_sockets(path: Path) -> bool:
    """Whether ssh can share a connection through path. It binds the socket
    under a temporary name and hard-links it, which some network and FUSE
    filesystems (Unraid's, for one) accept but then refuse connections."""
    tmp, link = path / f"probe{os.getpid()}", path / f"probe{os.getpid()}l"
    try:
        with socket.socket(socket.AF_UNIX) as server, socket.socket(socket.AF_UNIX) as client:
            server.bind(str(tmp))
            server.listen(1)
            os.link(tmp, link)
            tmp.unlink()
            client.settimeout(2)
            client.connect(str(link))
        return True
    except OSError:
        return False
    finally:
        tmp.unlink(missing_ok=True)
        link.unlink(missing_ok=True)


@lru_cache
def _pick_control_dir(runtime: str | None, config_dir: Path) -> Path:
    fallback = config_dir / "sockets"
    shared_tmp = Path(tempfile.gettempdir()) / f"unisonmaster-{os.getuid()}"
    for path in ([Path(runtime) / "unisonmaster"] if runtime else []) + [fallback, shared_tmp]:
        try:
            path.mkdir(parents=True, exist_ok=True)
            # anyone can create names in /tmp: only use a folder that is ours
            if path.is_symlink() or path.stat().st_uid != os.getuid():
                continue
            path.chmod(0o700)
        except OSError:
            continue  # containers often set XDG_RUNTIME_DIR but not the folder
        if _holds_sockets(path):
            return path
    return fallback


def _control_dir() -> Path:
    """Directory for ssh ControlMaster sockets (must not contain spaces:
    unison splits the -sshargs string on whitespace)."""
    return _pick_control_dir(os.environ.get("XDG_RUNTIME_DIR"), CONFIG_DIR)


def ssh_base_options(settings: dict) -> list[str]:
    """The shared ssh -o options as a flat argv list, reused verbatim by the
    unison -sshargs string and by direct ssh calls (conflicts stat), so the
    two can never drift. Control sockets are shared per host: restarts,
    conflict scans and repeated syncs skip the SSH handshake (and password)."""
    opts = [
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ControlMaster=auto",
        "-o", f"ControlPath={_control_dir()}/um-%C",
        "-o", "ControlPersist=600",
        # a computer that is off may not even refuse: don't wait 2 minutes
        "-o", "ConnectTimeout=15",
        # detect dead connections in ~30 s so the watch supervisor restarts
        "-o", "ServerAliveInterval=10",
        "-o", "ServerAliveCountMax=3",
    ]
    if settings["fast_ciphers"]:
        opts += ["-o", f"Ciphers={_FAST_CIPHERS}"]
    if settings["ssh_compression"]:
        opts += ["-o", "Compression=yes"]
    return opts


def _ssh_options(settings: dict) -> str:
    """The same options as one whitespace-joined string for unison -sshargs
    (unison re-splits it on whitespace, so the socket path must be space-free)."""
    return " ".join(ssh_base_options(settings))


def escape_pattern(path: str) -> str:
    """path as a Name/Path pattern that matches just that path."""
    path = re.sub(r"([][\\*?{},])", r"\\\1", path)
    # unison trims patterns and splits them at " -> "
    path = re.sub(r"^ | $", "[ ]", path)
    return re.sub(r" (?=-> )", "[ ]", path)


def add_user_bin_to_path() -> None:
    """Desktop launches often lack ~/.local/bin, where a static unison and its
    unison-fsmonitor (which unison itself looks up on PATH) tend to live."""
    user_bin = os.path.expanduser("~/.local/bin")
    path = os.environ.get("PATH", os.defpath).split(os.pathsep)
    if user_bin not in path:
        os.environ["PATH"] = os.pathsep.join([*path, user_bin])


def local_unison_version() -> str:
    """What `unison -version` prints here, "" when it cannot run."""
    try:
        return subprocess.run(["unison", "-version"], capture_output=True, text=True,
                              timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def has_fsmonitor() -> bool:
    """unison looks for its helper on PATH and beside its own binary."""
    beside = os.path.join(os.path.dirname(shutil.which("unison") or ""), "unison-fsmonitor")
    return bool(shutil.which("unison-fsmonitor")) or os.access(beside, os.X_OK)


def preflight(profile: dict) -> str | None:
    """What makes starting unison for this pair pointless, in plain words."""
    if not shutil.which("unison"):
        return ("Unison is not installed on this computer (looked in PATH and "
                "~/.local/bin). Install the 'unison' package and try again.")
    if not os.path.isdir(profile["local"]):
        # unison would create it, or take it for a folder whose files were
        # all deleted
        return (f"The local folder {profile['local']} does not exist. If it is on another "
                "drive, connect it first. Nothing was synced.")
    if direction(profile) not in DIRECTIONS:
        return (f"This pair syncs in a way this version does not know "
                f"(“{direction(profile)}”). Edit it, or update UnisonMaster.")
    if profile.get("password") and not shutil.which("sshpass"):
        return ("This pair uses a password, which needs the 'sshpass' program. "
                "Install it, or use an SSH key.")
    return None


def backup_dir(profile: dict) -> str:
    """Where each side keeps the versions this pair takes away, relative to
    the home folder there. One per pair: in a shared one, files with the same
    path in two pairs would push out each other's copies."""
    name = re.sub(r"[^A-Za-z0-9]+", "-", os.path.basename(profile["local"].rstrip("/")))
    key = hashlib.sha256("\n".join(roots(profile)).encode()).hexdigest()[:8]
    return f".unison/backup-{name.strip('-')[:30]}-{key}"


def backup_args(profile: dict) -> list[str]:
    """Versioned-copy flags for the runs that may overwrite or delete:
    conflict -force, deletion apply/restore, wipe recovery, one-way copies.

    -backuploc central keeps the copies in backup_dir() of the side that
    loses a version (the latest under its own name, older ones with the
    prefix), and never next to the file: inside a .git folder they
    break Git (a copy under refs/ is a branch with an invalid name, a renamed
    .idx makes its pack unreadable). The folder is relative because the server
    would take an absolute path as one of its own; unison resolves it from
    where it runs, the home folder (see prepare_unison_process).
    "Name *" alone skips names that start with a dot, such as .env.
    Two-way syncs never carry these flags, so unchanged files cost nothing.
    $VERSION in the prefix is mandatory: unison aborts (exit 3) without it.

    No -copyonconflict: it adds a second, visible "f (conflict on <date>)"
    copy that the next sync then spreads to both sides.
    """
    return ["-backup", "Name *", "-backup", "Name .*",
            "-backuploc", "central", "-backupdir", backup_dir(profile),
            "-backupprefix", BACKUP_PREFIX + "$VERSION.",
            "-maxbackups", "5"]


def common_args(profile: dict) -> list[str]:
    """Flags shared by every unison invocation (sync, watch, scan, resolve)."""
    settings = load_settings()
    args = ["-times", "-sshargs", _ssh_options(settings)]
    args += ["-maxthreads", str(settings["max_threads"])]
    if settings["large_file_resume"]:
        # files above the threshold go through unison's default copyprog
        # (rsync --inplace), which resumes interrupted transfers
        args += ["-copythreshold", str(settings["large_file_threshold_mb"] * 1024)]
    if profile.get("servercmd"):
        args += ["-servercmd", profile["servercmd"]]
    for pattern in profile.get("ignores", []):
        args += ["-ignore", pattern]
    # Never sync backup copies (see BACKUP_PREFIX); the prefix is
    # reserved by this tool, so ignoring it cannot hide user files.
    args += ["-ignore", f"Name {BACKUP_PREFIX}*"]
    return args


# Which way a pair syncs. A pair without the key is two-way.
DIRECTIONS = ("both", "to_remote", "to_local")


def direction(profile: dict) -> str:
    return profile.get("direction", "both")


def one_way_args(profile: dict) -> list[str]:
    """Flags of a one-way copy; empty for a two-way pair.

    -force <source> settles every difference in favour of the source.
    -nodeletion <target> keeps files that exist only there (without it -force
    deletes them). The three flags on the source are a safety net: whatever
    unison decides, it may not touch that side. Overwritten versions go to
    backup_dir() on the target.
    """
    if direction(profile) == "both":
        return []
    source, target = roots(profile)
    if direction(profile) == "to_local":
        source, target = target, source
    return ["-force", source, "-nodeletion", target,
            "-nodeletion", source, "-nocreation", source, "-noupdate", source,
            *backup_args(profile)]


def deletion_guard_args(profile: dict) -> list[str]:
    """-nodeletion on both roots: unison never propagates a deletion by
    itself; each held item is listed as a 'skipped: … (would delete …)'
    line and the run exits 1.  The argument must match a root string
    verbatim or unison aborts."""
    if not load_settings()["deletion_guard"]:
        return []
    args: list[str] = []
    for root in roots(profile):
        args += ["-nodeletion", root]
    return args


def build_argv(
    profile: dict, *, watch: bool = False, poll_fallback: bool = False
) -> list[str]:
    """The complete argv for a sync or watch run of one pair.

    No -prefer flag on a two-way pair: files changed on both sides are
    SKIPPED (exit 1) for the Conflicts dialog instead of silently overwriting
    the older side. The dialog's -force reruns carry backup_args(), so the loser is preserved
    with one bulk-confirmed click. Conflict scans and deletion-guard reruns
    build their own differently shaped invocations from roots()/common_args()
    instead — they are not syncs and share no ordering with one, so folding
    them in here would mean one API shaped like none of its four callers.
    """
    args = (roots(profile)
            + ["-batch", "-auto"]
            + (one_way_args(profile) or deletion_guard_args(profile))
            + common_args(profile))
    if watch:
        args += ["-repeat", "watch" if not poll_fallback else str(POLL_INTERVAL_SEC)]
    return args


def process_env_and_sshcmd(profile: dict) -> tuple[QProcessEnvironment, list[str], str]:
    """Environment plus a throwaway -sshcmd wrapper for every invocation.

    Returns (env, extra_args, wrapper_path); the caller must unlink
    wrapper_path when the process is done.

    The wrapper reopens stderr through /proc/self/fd/2 so ssh gets a private
    file description on the same pipe: OpenSSH puts its std fds in
    non-blocking mode for the whole session, and O_NONBLOCK lives on the
    description, so sharing unison's merged stdout/stderr flips unison's own
    stdout and kills it with Sys_blocked_io (unison issue #605, wontfix
    upstream). When the profile has a password, the wrapper runs
    `sshpass -e ssh` with the password passed through SSHPASS (never on the
    command line).
    """
    env = QProcessEnvironment.systemEnvironment()
    password = profile.get("password", "")
    ssh = "sshpass -e ssh" if password else "ssh"
    wrapper = tempfile.NamedTemporaryFile(
        "w", prefix="unison_ssh_", suffix=".sh", delete=False
    )
    wrapper.write(f'#!/bin/sh\nexec {ssh} "$@" 2>/proc/self/fd/2\n')
    wrapper.close()
    os.chmod(wrapper.name, stat.S_IRWXU)
    if password:
        env.insert("SSHPASS", password)
    return env, ["-sshcmd", wrapper.name], wrapper.name


def prepare_unison_process(
    parent, profile: dict
) -> tuple[QProcess, str, list[str]]:
    """A configured (environment + merged channels) but not-yet-started
    unison QProcess, plus its throwaway -sshcmd wrapper path and the extra
    argv (``-sshcmd <wrapper>``) to append after the unison flags.

    The caller wires the signals it needs, starts the process with
    ``proc.start("unison", args + extra)``, and unlinks the wrapper (via
    cleanup_wrapper) once the process has finished. Centralises the
    env/wrapper/channel boilerplate shared by every unison invocation.
    """
    env, extra, wrapper = process_env_and_sshcmd(profile)
    proc = QProcess(parent)
    proc.setProcessEnvironment(env)
    # backup_dir() is relative to it, and unison creates only its last level
    home = os.path.expanduser("~")
    os.makedirs(os.path.join(home, ".unison"), mode=0o700, exist_ok=True)
    proc.setWorkingDirectory(home)
    proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
    return proc, wrapper, extra


def cleanup_wrapper(path: str | None):
    if path:
        try:
            os.unlink(path)
        except OSError:
            pass


def sweep_stale_wrappers() -> None:
    """Remove -sshcmd wrapper scripts left in the temp dir by a crashed run.
    Only files matching unison's own 'unison_ssh_*.sh' prefix are touched;
    assumes a single running instance. Never raises."""
    pattern = os.path.join(tempfile.gettempdir(), "unison_ssh_*.sh")
    for path in glob.glob(pattern):
        try:
            os.unlink(path)
        except OSError:
            pass
