"""Configuration paths, profile persistence, and generated assets."""

import json
import os
from datetime import datetime
from pathlib import Path

CONFIG_DIR = Path.home() / ".config" / "UnisonMaster"
CONFIG_FILE = CONFIG_DIR / "profiles.json"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
CHECK_SVG = CONFIG_DIR / "check.svg"
APP_ICON_SVG = CONFIG_DIR / "app-icon.svg"
ICON_DIR = CONFIG_DIR / "icons"

# watch polling cadence used when unison-fsmonitor is unavailable: the
# -repeat interval and the label text derive from this one value
POLL_INTERVAL_SEC = 30

# global transfer settings, applied to every pair on the next unison start
DEFAULT_SETTINGS = {
    "ssh_compression": False,       # -o Compression=yes (slow links only)
    "fast_ciphers": True,           # prefer AES-GCM, keep default fallbacks
    "max_threads": 20,              # unison -maxthreads (20 = unison default)
    "large_file_resume": False,     # -copythreshold → rsync, needs rsync both sides
    "large_file_threshold_mb": 100,
    "deletion_guard": True,         # -nodeletion both roots + confirm dialog
    "keep_running": False,          # closing the window keeps the app in the tray
}

_APP_ICON = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" rx="14" fill="#2f6feb"/>'
    '<g fill="none" stroke="#ffffff" stroke-width="4" '
    'stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M20 28 A14 14 0 0 1 44 22"/>'
    '<path d="M44 36 A14 14 0 0 1 20 42"/>'
    '</g>'
    '<path fill="#ffffff" d="M43 15 l4 9 -10 0 z"/>'
    '<path fill="#ffffff" d="M21 49 l-4 -9 10 0 z"/>'
    '</svg>'
)

# a profile is usable only if it carries the roots ProfileRow dereferences
REQUIRED_PROFILE_KEYS = ("local", "host", "user", "port", "remote")
# a cloud pair has an account of ours instead of a server
REQUIRED_CLOUD_KEYS = ("local", "cloud", "remote")

_last_skipped = 0
# entries load_profiles() could not use (bad edit, or written by another
# version); save_profiles() writes them back so they are never lost
_unusable: list = []
# (mtime, size) of each JSON file as this process last read or wrote it;
# see _write_json
_known: dict[Path, tuple[int, int]] = {}


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _read_json(path: Path):
    """The parsed file, or None when it is missing or unreadable."""
    before = _stamp(path)
    try:
        # -sig: a file saved by a Windows editor may start with a BOM
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        _known.pop(path, None)
        return None
    if before:
        _known[path] = before
    return data


def _write_json(path: Path, data, *, mode: int = 0o666) -> Path | None:
    """Save data, never destroying content this process has not read: a file
    that is corrupt, or was edited behind our back, is renamed first.
    Returns the renamed file, if any."""
    path.parent.mkdir(parents=True, exist_ok=True)
    kept = None
    on_disk = _stamp(path)
    if on_disk and on_disk != _known.get(path):
        kept = path.with_name(f"{path.name}.kept-{datetime.now():%Y%m%d-%H%M%S}")
        os.replace(path, kept)
    try:
        _atomic_write_text(path, json.dumps(data, indent=2, ensure_ascii=False), mode=mode)
    except OSError:
        if kept:
            os.replace(kept, path)
        raise
    stamp = _stamp(path)
    if stamp:
        _known[path] = stamp
    return kept


def _atomic_write_text(path: Path, text: str, *, mode: int = 0o666) -> None:
    """Write text via a temp sibling + os.replace, so a crash or full disk
    can never leave a truncated file behind (the same pattern gitignore_db
    uses for its cache). The temp file lives in the same directory so the
    rename is atomic on one filesystem, and is created with mode (e.g. 0o600)
    so a password-bearing file is at no point readable by others."""
    path = Path(os.path.realpath(path))  # keep a symlinked dotfile a symlink
    tmp = path.with_name(f"{path.name}.tmp{os.getpid()}")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())  # or a power cut can leave an empty file
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _write_if_changed(path: Path, text: str) -> None:
    """Write startup assets only when missing or stale (icons.py already does
    this for per-icon SVGs): rewriting identical files every launch costs
    needless writes and needlessly invalidates backups/caches keyed on mtime."""
    try:
        if path.read_text(encoding="utf-8") == text:
            return
    except (OSError, UnicodeDecodeError):
        pass
    path.write_text(text, encoding="utf-8")


def ensure_assets() -> None:
    """Write runtime assets referenced by the stylesheet (QSS can't embed SVGs)."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    _write_if_changed(
        CHECK_SVG,
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
        '<path d="M3.5 8.5 6.5 11.5 12.5 4.5" stroke="white" stroke-width="2.2" '
        'fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    )
    _write_if_changed(APP_ICON_SVG, _APP_ICON)


def _usable_profile(entry) -> dict | None:
    """entry with its harmless quirks normalised, or None if a pair cannot be
    built from it."""
    if not isinstance(entry, dict):
        return None
    cloud = "cloud" in entry
    required = REQUIRED_CLOUD_KEYS if cloud else REQUIRED_PROFILE_KEYS
    if any(k not in entry for k in required):
        return None
    p = dict(entry)
    if isinstance(p.get("port"), str) and p["port"].isdigit():
        p["port"] = int(p["port"])
    for key in ("name", "password", "servercmd"):
        if key in p and p[key] is None:
            p[key] = ""
    if p.get("ignores") is None:
        p["ignores"] = []
    texts = [p[k] for k in required if k != "port"]
    ok = (all(isinstance(t, str) and t for t in texts)
          and (cloud or type(p["port"]) is int and 0 < p["port"] < 65536)
          and all(isinstance(p.get(k, ""), str)
                  for k in ("name", "password", "servercmd", "direction"))
          and isinstance(p["ignores"], list)
          and all(isinstance(i, str) for i in p["ignores"]))
    if not ok:
        return None
    if type(p.get("last_sync")) not in (int, float):
        p.pop("last_sync", None)
    return p


def load_profiles() -> list[dict]:
    """Return only well-formed profiles, so a corrupt or hand-edited
    profiles.json can never crash startup. The file is left untouched, and
    the entries that could not be used are written back by save_profiles."""
    global _last_skipped, _unusable
    _last_skipped, _unusable = 0, []
    data = _read_json(CONFIG_FILE)
    if not isinstance(data, list):
        _known.pop(CONFIG_FILE, None)  # not ours: keep it aside on save
        return []
    valid: list[dict] = []
    for entry in data:
        profile = _usable_profile(entry)
        if profile is None:
            _unusable.append(entry)
        else:
            valid.append(profile)
    _last_skipped = len(_unusable)
    return valid


def skipped_profiles() -> int:
    """How many entries the most recent load_profiles() could not use."""
    return _last_skipped


def profiles_unreadable() -> bool:
    """profiles.json exists but the last load_profiles() could not read it."""
    return CONFIG_FILE.exists() and CONFIG_FILE not in _known


def save_profiles(profiles: list[dict]) -> Path | None:
    """Private (the JSON may contain passwords); returns see _write_json."""
    return _write_json(CONFIG_FILE, profiles + _unusable, mode=0o600)


def load_settings() -> dict:
    data = _read_json(SETTINGS_FILE)
    if not isinstance(data, dict):
        _known.pop(SETTINGS_FILE, None)
        data = {}
    # a value of the wrong type (bad edit) falls back to its default; keys
    # this version does not know are passed through
    return {**DEFAULT_SETTINGS, **{
        k: v for k, v in data.items()
        if k not in DEFAULT_SETTINGS or type(v) is type(DEFAULT_SETTINGS[k])
    }}


def save_settings(settings: dict) -> Path | None:
    return _write_json(SETTINGS_FILE, settings)
