"""Configuration paths, profile persistence, and generated assets."""

import json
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

_last_skipped = 0


def ensure_assets() -> None:
    """Write runtime assets referenced by the stylesheet (QSS can't embed SVGs)."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CHECK_SVG.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
        '<path d="M3.5 8.5 6.5 11.5 12.5 4.5" stroke="white" stroke-width="2.2" '
        'fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    )
    APP_ICON_SVG.write_text(_APP_ICON)


def load_profiles() -> list[dict]:
    """Return only well-formed profiles; count and drop malformed ones so a
    corrupt or hand-edited profiles.json can never crash startup. The file is
    left untouched — a bad transient edit is not destroyed."""
    global _last_skipped
    _last_skipped = 0
    try:
        data = json.loads(CONFIG_FILE.read_text())
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    valid: list[dict] = []
    for entry in data:
        if isinstance(entry, dict) and all(k in entry for k in REQUIRED_PROFILE_KEYS):
            valid.append(entry)
        else:
            _last_skipped += 1
    return valid


def skipped_profiles() -> int:
    """How many entries the most recent load_profiles() dropped as malformed."""
    return _last_skipped


def save_profiles(profiles: list[dict]) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(profiles, indent=2, ensure_ascii=False))
    CONFIG_FILE.chmod(0o600)  # the JSON may contain passwords


def load_settings() -> dict:
    try:
        data = json.loads(SETTINGS_FILE.read_text())
    except (OSError, json.JSONDecodeError):
        data = {}
    return {**DEFAULT_SETTINGS, **data}


def save_settings(settings: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(settings, indent=2, ensure_ascii=False))
