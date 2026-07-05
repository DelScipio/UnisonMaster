"""Shared helpers to build unison/ssh invocations from a profile."""

import os
import stat
import tempfile
from pathlib import Path

from PySide6.QtCore import QProcessEnvironment

from .config import CONFIG_DIR, load_settings

# prepended (^) to the client's default cipher list: AES-GCM is much faster
# than the default chacha20 on CPUs with AES-NI, and old servers still
# negotiate one of the untouched fallbacks
_FAST_CIPHERS = "^aes128-gcm@openssh.com,aes256-gcm@openssh.com"


def roots(profile: dict) -> list[str]:
    """The two unison roots: local path and ssh:// remote."""
    p = profile
    return [
        p["local"],
        f"ssh://{p['user']}@{p['host']}:{p['port']}/{p['remote']}",
    ]


def _control_dir() -> Path:
    """Directory for ssh ControlMaster sockets (must not contain spaces:
    unison splits the -sshargs string on whitespace)."""
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    path = Path(runtime) / "unisonmaster" if runtime else CONFIG_DIR / "sockets"
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def _ssh_options(settings: dict) -> str:
    opts = [
        "-o StrictHostKeyChecking=accept-new",
        # share one authenticated connection per host: restarts, conflict
        # scans and repeated syncs skip the SSH handshake (and password)
        "-o ControlMaster=auto",
        f"-o ControlPath={_control_dir()}/um-%C",
        "-o ControlPersist=600",
        # detect dead connections in ~30 s so the watch supervisor restarts
        "-o ServerAliveInterval=10",
        "-o ServerAliveCountMax=3",
    ]
    if settings["fast_ciphers"]:
        opts.append(f"-o Ciphers={_FAST_CIPHERS}")
    if settings["ssh_compression"]:
        opts.append("-o Compression=yes")
    return " ".join(opts)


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
    return args


def process_env_and_sshcmd(profile: dict) -> tuple[QProcessEnvironment, list[str], str | None]:
    """Environment plus extra unison args for password auth.

    Returns (env, extra_args, wrapper_path). When the profile has a password,
    a throwaway wrapper script runs `sshpass -e ssh` with the password passed
    through SSHPASS (never on the command line); the caller must unlink
    wrapper_path when the process is done.
    """
    env = QProcessEnvironment.systemEnvironment()
    password = profile.get("password", "")
    if not password:
        return env, [], None
    wrapper = tempfile.NamedTemporaryFile(
        "w", prefix="unison_ssh_", suffix=".sh", delete=False
    )
    wrapper.write('#!/bin/sh\nexec sshpass -e ssh "$@"\n')
    wrapper.close()
    os.chmod(wrapper.name, stat.S_IRWXU)
    env.insert("SSHPASS", password)
    return env, ["-sshcmd", wrapper.name], wrapper.name


def cleanup_wrapper(path: str | None):
    if path:
        try:
            os.unlink(path)
        except OSError:
            pass
