"""Pure translation of unison's output into log events.

No Qt in this module on purpose: every decision here is a function of a
string, so it can be tested string-in/record-out without a widget fixture.

This replaces the keyword-token colouring that used to live in MainWindow,
which guessed a line's severity by matching bare words like "error" and so
painted a file named error.log red. Levels here come from recognising what
the line actually is.
"""

import os
import re
from dataclasses import dataclass

Level = str  # "info" | "ok" | "warn" | "error"

# info and ok share a rank: the level filter offers All / Warnings and
# errors / Errors only, and "ok" is not more severe than "info"
LEVEL_RANK: dict[str, int] = {"info": 0, "ok": 0, "warn": 1, "error": 2}


@dataclass(frozen=True)
class LogEvent:
    """One rendered line. `pair` is "" for application-level messages."""

    when: float
    pair: str
    level: str
    message: str


# skipped: <path> (would delete a file with nodeletion or nodeletionpartial set)
_SKIPPED_DELETE_RE = re.compile(r"^\s*skipped: (.+) \(would delete .*\)\s*$")

# skipped: <path> (contents changed on both sides) — both replicas edited the
# file since the last sync and no -prefer flag picked a winner (verified
# against unison 2.54.0 output); the user resolves it in the Conflicts dialog
_SKIPPED_CONFLICT_RE = re.compile(r"^\s*skipped: (.+) \(contents changed on both sides\)\s*$")

# Connected [//johnwick//srv/gamma -> //localhost//home/x/gamma]
_CONNECTED_RE = re.compile(r"Connected \[//([^/]+)//")

# Synchronization complete at 14:32:15  (12 items transferred, 0 skipped, 0 failed)
_ITEMS_RE = re.compile(r"\((\d+) items? transferred")
_SKIPPED_COUNT_RE = re.compile(r"(\d+) skipped")

# [END] <verb> <path>
_END_VERBS = {
    "copying": ("ok", "↑ Copied"),
    "updating": ("ok", "↓ Updated"),
    "deleting": ("warn", "✕ Deleted"),
}

# whole phrases, never bare tokens: a path may contain the word "failed",
# but it will not contain "Host key verification failed"
_ERROR_SNIPPETS = (
    "fatal error",
    "host key verification failed",
    "identification has changed",
    "no route to host",
    "connection refused",
    "connection closed by",
    "permission denied",
    "could not connect",
    "server died",
)

_WARN_SNIPPETS = (
    "warning:",
    "watch interrupted",
    "retrying in",
)


def skipped_deletion_path(line: str) -> str | None:
    """The path in a unison 'skipped: … (would delete …)' line, if any."""
    m = _SKIPPED_DELETE_RE.match(line)
    return m.group(1) if m else None


def skipped_conflict_path(line: str) -> str | None:
    """The path in a unison 'skipped: … (contents changed …)' line, if any."""
    m = _SKIPPED_CONFLICT_RE.match(line)
    return m.group(1) if m else None


def classify(line: str, *, elapsed: float | None = None) -> tuple[str, str] | None:
    """Translate one raw unison line into (level, message).

    Returns None for chrome that carries no information — blank lines, the
    [BGN] half of each file action, and the reconcile column header.

    Anything unrecognised is returned verbatim at info level, so output from
    a future unison version degrades to today's behaviour rather than
    vanishing. Never raises.

    Progress lines, the scan spinner and the _NOISE_SNIPPETS list are
    intercepted by SyncEngine._handle_line before this is reached.
    """
    s = line.strip()
    if not s or s.startswith("[BGN]") or s.split() == ["local", "remote"]:
        return None

    if s.startswith("[END]"):
        rest = s[len("[END]"):].strip()
        verb, _, target = rest.partition(" ")
        known = _END_VERBS.get(verb)
        if known and target:
            level, word = known
            return (level, f"{word} {target}")
        return ("ok", rest)

    held = skipped_deletion_path(s)
    if held is not None:
        return ("warn", f"⚠ Held back deletion of {held}")

    conflict = skipped_conflict_path(s)
    if conflict is not None:
        return ("warn", f"⚠ Conflict: {conflict} changed on both sides — open Conflicts to pick a direction")

    if "Nothing to do" in s:
        return ("ok", "✓ Already up to date")

    if "Synchronization complete" in s:
        m = _ITEMS_RE.search(s)
        if m:
            count = int(m.group(1))
            summary = f"{count} item{'' if count == 1 else 's'}"
        else:
            summary = "done"
        skipped = _SKIPPED_COUNT_RE.search(s)
        n_skipped = int(skipped.group(1)) if skipped else 0
        if n_skipped:
            # a "successful" run that skipped files is partial: held deletions
            # get their own badge + prompt, conflicts get the warn line above,
            # and this summary must not report a green checkmark for either
            if elapsed is not None:
                return ("warn", f"⚠ Partial sync — {summary}, {n_skipped} skipped in {elapsed:.1f} s")
            return ("warn", f"⚠ Partial sync — {summary}, {n_skipped} skipped")
        if elapsed is not None:
            return ("ok", f"✓ Synced — {summary} in {elapsed:.1f} s")
        return ("ok", f"✓ Synced — {summary}")

    m = _CONNECTED_RE.search(s)
    if m:
        return ("info", f"Connected to {m.group(1)}")

    low = s.lower()
    if any(snippet in low for snippet in _ERROR_SNIPPETS):
        return ("error", f"✕ {s}")
    if any(snippet in low for snippet in _WARN_SNIPPETS):
        return ("warn", s)

    return ("info", s)


def short_path(path: str) -> str:
    """Render a path under $HOME as ~/…, leave anything else alone.

    Public because the card's path label shortens the same way — one rule,
    one place.
    """
    home = os.path.expanduser("~")
    if home and (path == home or path.startswith(home + "/")):
        return "~" + path[len(home):]
    return path


def command_summary(
    profile: dict,
    *,
    watch: bool = False,
    guard: bool = False,
    ignores: int | None = None,
) -> str:
    """The one-line stand-in for the ~600-character unison command line.

    The full argv is still reachable from the card's ⋯ menu; this is what
    goes in the log, where the real thing was unreadable.
    """
    count = len(profile.get("ignores", [])) if ignores is None else ignores
    out = (f"$ unison {short_path(profile['local'])} ⇄ "
           f"{profile['host']} {profile['remote']}")
    if watch:
        out += " · watch"
    if guard:
        out += " · deletion guard on"
    if count:
        out += f" · {count} ignore{'' if count == 1 else 's'}"
    return out
