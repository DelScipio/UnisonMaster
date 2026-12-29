"""Generated SVG icon set.

Written to ~/.config/UnisonMaster/icons/ at startup, the same way config.py
already generates check.svg and app-icon.svg — QSS cannot embed SVG data and
Qt needs a file path. Hand-written sources mean no icon-theme dependency and
identical rendering on every distro.

Sources carry an @C@ placeholder wherever a colour belongs, so one source
serves every colour variant a state needs.
"""

from PySide6.QtGui import QIcon

from .config import ICON_DIR

NEUTRAL = "#9aa3b2"

_STROKE = ('fill="none" stroke="@C@" stroke-width="2" '
           'stroke-linecap="round" stroke-linejoin="round"')


def _svg(body: str) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
            f'{_STROKE}>{body}</svg>')


ICONS: dict[str, str] = {
    # actions
    "sync": _svg('<polyline points="23 4 23 10 17 10"/>'
                 '<polyline points="1 20 1 14 7 14"/>'
                 '<path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10'
                 'M1 14l4.64 4.36A9 9 0 0 0 20.49 15"/>'),
    "watch": _svg('<circle cx="12" cy="12" r="2"/>'
                  '<path d="M16.24 7.76a6 6 0 0 1 0 8.49m-8.48 0a6 6 0 0 1 0-8.49"/>'
                  '<path d="M19.07 4.93a10 10 0 0 1 0 14.14'
                  'm-14.14 0a10 10 0 0 1 0-14.14"/>'),
    "filter": _svg('<polygon points="22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3"/>'),
    "merge": _svg('<circle cx="18" cy="18" r="3"/><circle cx="6" cy="6" r="3"/>'
                  '<path d="M6 21V9a9 9 0 0 0 9 9"/>'),
    "edit": _svg('<path d="M12 20h9"/>'
                 '<path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4z"/>'),
    "trash": _svg('<polyline points="3 6 5 6 21 6"/>'
                  '<path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6'
                  'm3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>'
                  '<line x1="10" y1="11" x2="10" y2="17"/>'
                  '<line x1="14" y1="11" x2="14" y2="17"/>'),
    "more": _svg('<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/>'
                 '<circle cx="19" cy="12" r="1"/>'),
    # path decoration
    "folder": _svg('<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5'
                   'a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>'),
    "server": _svg('<rect x="2" y="2" width="20" height="8" rx="2"/>'
                   '<rect x="2" y="14" width="20" height="8" rx="2"/>'
                   '<line x1="6" y1="6" x2="6.01" y2="6"/>'
                   '<line x1="6" y1="18" x2="6.01" y2="18"/>'),
    "swap": _svg('<polyline points="17 1 21 5 17 9"/><path d="M3 5h18"/>'
                 '<polyline points="7 23 3 19 7 15"/><path d="M21 19H3"/>'),
    # states
    "idle": _svg('<circle cx="12" cy="12" r="8"/>'),
    "plug": _svg('<path d="M12 22v-5"/><path d="M9 7V2M15 7V2"/>'
                 '<path d="M6 7h12v3a6 6 0 0 1-12 0z"/>'),
    "clock": _svg('<path d="M1 4v6h6"/>'
                  '<path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"/>'
                  '<path d="M12 8v4l3 2"/>'),
    "moon": _svg('<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>'),
    "alert": _svg('<circle cx="12" cy="12" r="9"/>'
                  '<line x1="12" y1="8" x2="12" y2="13"/>'
                  '<line x1="12" y1="16.5" x2="12.01" y2="16.5"/>'),
    "warn": _svg('<path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94'
                 'a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/>'
                 '<line x1="12" y1="9" x2="12" y2="13"/>'
                 '<line x1="12" y1="17" x2="12.01" y2="17"/>'),
}

# the card's seven states, mapped onto distinct shapes so the state is legible
# without colour vision and without waiting for a tooltip
STATE_ICONS = {
    "idle": "idle",
    "connect": "plug",
    "running": "sync",
    "watching": "watch",
    "retry": "clock",
    "offline": "moon",
    "error": "alert",
}

STATE_COLORS = {
    "idle": "#8b93a1",
    "connect": "#7ec8ff",
    "running": "#f0a24b",
    "watching": "#2f9e44",
    "retry": "#f0a24b",
    "offline": "#8b93a1",
    "error": "#ff6b6b",
}

_CACHE: dict[tuple[str, str], QIcon] = {}


def icon_path(name: str, color: str = NEUTRAL) -> str:
    """Path to the SVG for this name/colour, (re)writing it whenever the
    on-disk file doesn't match what the source would produce. This repairs a
    truncated or corrupt file left behind by a killed process or full disk,
    the same way config.ensure_assets() never trusts a stale asset."""
    color = "#" + color.lower().lstrip("#")
    source = ICONS[name]
    try:
        ICON_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        # ensure_icons() runs in app.main() before the window exists: a
        # full disk, a read-only home, or a path component that's a file
        # must not crash startup. A missing/stale icon renders blank,
        # which is survivable.
        pass
    path = ICON_DIR / f"{name}-{color.lstrip('#')}.svg"
    expected = source.replace("@C@", color)
    try:
        stale = path.read_text() != expected
    except (OSError, UnicodeDecodeError):
        stale = True
    if stale:
        try:
            path.write_text(expected)
        except OSError:
            # ensure_icons() runs in app.main() before the window exists: a
            # disk-full or IsADirectoryError here must not crash startup.
            # A missing/stale icon renders blank, which is survivable.
            pass
    return path.as_posix()


def icon(name: str, color: str = NEUTRAL) -> QIcon:
    """A QIcon for this name/colour, cached for the life of the process."""
    key = (name, "#" + color.lower().lstrip("#"))
    if key not in _CACHE:
        _CACHE[key] = QIcon(icon_path(name, color))
    return _CACHE[key]


def ensure_icons() -> None:
    """Write the neutral variant of every icon, so QSS can reference it."""
    for name in ICONS:
        icon_path(name)
