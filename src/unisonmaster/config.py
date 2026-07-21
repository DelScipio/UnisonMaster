"""Configuration paths, profile persistence, and generated assets."""

import json
from pathlib import Path

CONFIG_DIR = Path.home() / ".config" / "UnisonMaster"
CONFIG_FILE = CONFIG_DIR / "profiles.json"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
CHECK_SVG = CONFIG_DIR / "check.svg"

# global transfer settings, applied to every pair on the next unison start
DEFAULT_SETTINGS = {
    "ssh_compression": False,       # -o Compression=yes (slow links only)
    "fast_ciphers": True,           # prefer AES-GCM, keep default fallbacks
    "max_threads": 20,              # unison -maxthreads (20 = unison default)
    "large_file_resume": False,     # -copythreshold → rsync, needs rsync both sides
    "large_file_threshold_mb": 100,
    "deletion_guard": True,         # -nodeletion both roots + confirm dialog
}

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
