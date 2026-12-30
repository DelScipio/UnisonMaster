"""Pure text formatting for the card status and activity labels (no Qt)."""

import re
from datetime import datetime

from .config import POLL_INTERVAL_SEC

# transfer detail, e.g. "0/1 (139 MiB of 2.38 GiB) 2.4 MiB/s 00:13:30 ETA"
_SPEED_RE = re.compile(r"([\d.]+\s\S+/s)")
_ETA_RE = re.compile(r"(\S+)\s+ETA\s*$")


def format_last_sync(epoch: float, now: datetime | None = None) -> str:
    now = now or datetime.now()
    stamp = datetime.fromtimestamp(epoch)
    if stamp.date() == now.date():
        return stamp.strftime("%H:%M")
    return stamp.strftime("%Y-%m-%d %H:%M")


def state_label(
    state: str,
    *,
    pct: int | None = None,
    poll: bool = False,
    poll_secs: int = POLL_INTERVAL_SEC,
    retry_secs: int | None = None,
    last_sync: float | None = None,
    now: datetime | None = None,
) -> str:
    if state == "idle":
        if isinstance(last_sync, (int, float)) and last_sync > 0:
            return f"Idle · synced {format_last_sync(last_sync, now)}"
        return "Idle"
    if state == "connect":
        return "Connecting…"
    if state == "running":
        return f"Syncing {pct}%" if pct is not None else "Syncing…"
    if state == "watching":
        if not poll:
            return "Watching (instant)"
        every = f"{poll_secs} s" if poll_secs < 60 else f"{poll_secs // 60} min"
        return f"Watching (polling every {every})"
    if state == "retry":
        return f"Reconnecting in {retry_secs} s" if retry_secs else "Reconnecting…"
    if state == "offline":  # normal, not a failure: the other computer is off
        return f"Offline · trying again in {retry_secs} s" if retry_secs else "Offline"
    if state == "error":
        return "Failed — see log"
    return ""


def transfer_activity(filename: str | None, detail: str) -> str:
    parts = [filename] if filename else []
    speed = _SPEED_RE.search(detail)
    if speed:
        parts.append(speed.group(1))
    eta = _ETA_RE.search(detail)
    if eta:
        parts.append(f"ETA {eta.group(1)}")
    return " · ".join(parts) if parts else detail
