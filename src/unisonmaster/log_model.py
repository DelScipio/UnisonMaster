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

# skipped: <path> (<what> changed on both sides) — both replicas changed the
# file since the last sync and no -prefer flag picked a winner (verified
# against unison 2.54.0 output); the user resolves it in the Conflicts dialog.
# <what> is "contents", or "properties" when only date/permissions differ;
# changed here but deleted there reads "(conflicting updates)" instead.
_SKIPPED_CONFLICT_RE = re.compile(r"^\s*skipped: (.+) \((?:.+ changed on both sides|conflicting updates)\)\s*$")

_SKIPPED_RE = re.compile(r"^\s*skipped: (.+) \([^()]*\)\s*$")

# the lines unison prints after the summary, one per skipped or failed item
_DETAIL_RE = re.compile(r"^\s*(?:skipped|failed): .")

# Connected [//johnwick//srv/gamma -> //localhost//home/x/gamma]
_CONNECTED_RE = re.compile(r"Connected \[//([^/]+)//")

# Synchronization complete at 14:32:15  (12 items transferred, 0 skipped, 0 failed)
# ("incomplete" when something failed)
_SUMMARY_RE = re.compile(r"^Synchronization (?:in)?complete\b")
_ITEMS_RE = re.compile(r"\((\d+) items? transferred")
_SKIPPED_COUNT_RE = re.compile(r"(\d+) skipped")
_FAILED_COUNT_RE = re.compile(r"(\d+) failed")

# [END] <verb> <path>; 2.54 writes "Copying x", "Updating file x"
_END_VERBS = {
    "copying": ("ok", "↑ Copied"),
    "updating": ("ok", "↓ Updated"),
    "deleting": ("warn", "✕ Deleted"),
}
_UPDATING_WHAT_RE = re.compile(r"^(?:file|properties for|link) (?=.)")

# transfer progress lines rewritten in place by unison, e.g.
#   5% 0/1 (139 MiB of 2.38 GiB) 2.4 MiB/s 00:13:30 ETA
_PROGRESS_RE = re.compile(r"^\s*(\d{1,3})%\s+(.*\bETA)\s*$")

# scan spinner rewritten in place during "Looking for changes", e.g.
#   \ GammaSegmenter/RawSets/_consumed/bs80k_wholebody/headANT/1909.jpg
SPINNER_RE = re.compile(r"^[\\|/-] ")

# chatter hidden from the log so only per-file lines and results remain
_NOISE_RE = re.compile(
    r"Unison \S+ .*(?:Contacting server|(?:started|finished) propagating changes)"
    r"|Looking for changes|Waiting for changes from server|Reconciling changes"
    r"|Propagating updates|No updates to propagate|Saving synchronizer state"
    r"|Sleeping for|Starting\.\.\.|\[BGN\]|\[CONFLICT\] Skipping "
    r"|Shortcut: copied |\w+ changed on both sides$"
    # the plan, repeated by the [END] and skipped: lines
    r"|(?:[a-z ]+? )?(?:<-\?->|---->|<----|====>|<====|<=\?=>)(?: |$)"
    r"|\S+ *: (?:absent|deleted|(?:(?:new|changed|unchanged) )?"
    r"(?:file|dir|link|symlink|props)\b.* modified on )")

# the paragraph under "Warning: No archive files were found for these roots"
_FIRST_SYNC_RE = re.compile(
    r"This can happen either|because this is the first time you have|"
    r"or because you have upgraded Unison|archive format\.|"
    r"Update detection may take a while|large\.$|Unison will assume that the|"
    r"was completely empty\.|will be reported as conflicts|replica will be judged as new|"
    r"If the two replicas are identical|If you see this message repeatedly|"
    r"is getting its address from DHCP|between synchronizations\.|environment variable for advice")

FIRST_SYNC = "Warning: No archive files were found"

# whole phrases, never bare tokens: a path may contain the word "failed",
# but it will not contain "Host key verification failed"
_ERROR_SNIPPETS = (
    "fatal error",
    "lost connection with the server",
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


# "deleted  <=?=>            path  ": the plan's line for an item the guard holds
# back, with what happened locally and on the server in fixed-width columns
_HELD_PLAN_RE = re.compile(r"^(.{8}) <=\?=> (.{8})   (.+)  $")


def held_change(line: str) -> tuple[str, str, str] | None:
    """(path, side that lost it, what happened there) from such a line. What
    happened is "deleted", or e.g. "new link" when something else replaced it."""
    m = _HELD_PLAN_RE.match(line)
    if not m:
        return None
    here, there = m.group(1).strip(), m.group(2).strip()
    if here == "deleted" or (here and there != "deleted"):
        return m.group(3), "local", here
    return (m.group(3), "remote", there) if there else None


def skipped_conflict_path(line: str) -> str | None:
    """The path in a unison 'skipped: … (… changed on both sides)' line, if any."""
    m = _SKIPPED_CONFLICT_RE.match(line)
    return m.group(1) if m else None


def skipped_path(line: str) -> str | None:
    """The path in any other unison 'skipped: … (why)' line."""
    m = _SKIPPED_RE.match(line)
    return m.group(1) if m else None


def progress_of(line: str) -> tuple[int, str] | None:
    """(percent, detail) if line is a transfer progress line."""
    m = _PROGRESS_RE.match(line)
    return (min(int(m.group(1)), 100), m.group(2).strip()) if m else None


def is_detail(line: str) -> bool:
    """One of the per-item lines that follow the summary."""
    return bool(_DETAIL_RE.match(line))


def summary_counts(line: str) -> tuple[int, int, int] | None:
    """(transferred, skipped, failed) if line is unison's end-of-run summary."""
    if not _SUMMARY_RE.match(line.strip()):
        return None
    return tuple(int(m.group(1)) if (m := pattern.search(line)) else 0
                 for pattern in (_ITEMS_RE, _SKIPPED_COUNT_RE, _FAILED_COUNT_RE))


# ---------- why a run died ----------

# what ssh prints when the other machine is off, asleep or out of reach
_OFFLINE_RE = re.compile(
    r"^(?:ssh: connect to host .+? port \d+: (?P<why>.+)"
    r"|ssh: (?P<dns>Could not resolve hostname .+)"
    r"|(?P<drop>Timeout, server .+ not responding|Connection (?:closed|reset|timed out)\b.*"
    r"|kex_exchange_identification: .+|client_loop: send disconnect.*"
    r"|banner exchange: .+))$")


def offline_reason(line: str) -> str | None:
    """Why ssh could not reach the server, if that is what line says."""
    m = _OFFLINE_RE.match(line.strip())
    return (m.group("why") or m.group("dns") or m.group("drop")).rstrip(".") if m else None


_AUTH_RE = re.compile(
    r"Permission denied(?: \((?:publickey|password|keyboard|gssapi|hostbased)|, please try again)"
    r"|Too many authentication failures")
_NO_COMMAND_RE = re.compile(r"(?:command )?not found|No such file or directory|Permission denied")
_BAD_PATTERN_RE = re.compile(r"(?:bad pattern: *|Malformed pattern *\"? *)(.+?)\s*\"?\.?$")
_NO_ROOT_RE = re.compile(r"Cannot find canonical name of (.+?): unable to cd")


def fatal_reason(tail: str, profile: dict, *, connected: bool) -> str | None:
    """Plain-words explanation when a run died of something that retrying
    cannot fix and the user has to; None for anything else."""
    host = profile["host"]
    if _AUTH_RE.search(tail):
        how = "the password" if profile.get("password") else "your SSH key"
        return f"{host} refused the login: check the user name and {how}."
    for line in tail.splitlines():
        if m := _BAD_PATTERN_RE.search(line):
            return f"Unison does not accept the ignore pattern “{m.group(1)}”. Fix it in Ignores."
        if m := _NO_ROOT_RE.search(line):
            side = f"on {host}" if "Server:" in line else "on this computer"
            return (f"The folder {m.group(1)} cannot be opened {side}, and neither can the "
                    "folder it is in. Check the path, or whether a drive is not mounted.")
        if not connected and _NO_COMMAND_RE.search(line):
            if "sshpass" in line:
                return ("This pair uses a password, which needs the 'sshpass' program. "
                        "Install it, or use an SSH key.")
            command = os.path.basename(profile.get("servercmd") or "unison")
            if command in line and not line.startswith(("Error", "Fatal")):
                return (f"Unison was not found on {host}. Install it there, or set its full "
                        "path in Edit ▸ Remote unison.")
    return None


def classify(line: str, *, elapsed: float | None = None) -> tuple[str, str] | None:
    """Translate one raw unison line into (level, message).

    Returns None for chrome that carries no information — blank lines, the
    [BGN] half of each file action, the reconcile column header and plan,
    progress, the scan spinner, and the paragraph about missing archives
    (whose first line is kept).

    Anything unrecognised is returned verbatim at info level, so output from
    a future unison version degrades to today's behaviour rather than
    vanishing. Never raises.
    """
    s = line.strip()
    if (not s or s.split() == ["local", "remote"] or line.startswith("\t")
            or _NOISE_RE.match(s) or _FIRST_SYNC_RE.match(s) or SPINNER_RE.match(s)
            or progress_of(line)):
        return None

    if s.startswith("[END]"):
        rest = s[len("[END]"):].strip()
        verb, _, target = rest.partition(" ")
        known = _END_VERBS.get(verb.lower())
        if known and target:
            level, word = known
            if verb == "Updating":
                target = _UPDATING_WHAT_RE.sub("", target)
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

    counts = summary_counts(s)
    if counts:
        count, n_skipped, n_failed = counts
        if _ITEMS_RE.search(s):
            summary = f"{count} item{'' if count == 1 else 's'}"
        else:
            summary = "done"
        if n_failed:
            skips = f", {n_skipped} skipped" if n_skipped else ""
            return ("error", f"✕ Incomplete sync — {summary}, {n_failed} failed{skips}")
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
    if s.startswith(("Error: ", "failed: ", "Failed [")) or any(
            snippet in low for snippet in _ERROR_SNIPPETS):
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


DIRECTION_ARROWS = {"both": "⇄", "to_remote": "→", "to_local": "←"}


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
    way = profile.get("direction", "both")
    out = (f"$ unison {short_path(profile['local'])} {DIRECTION_ARROWS.get(way, '?')} "
           f"{profile['host']} {profile['remote']}")
    if watch:
        out += " · watch"
    if way != "both":
        out += " · one-way, deletes nothing"
    elif guard:
        out += " · deletion guard on"
    if count:
        out += f" · {count} ignore{'' if count == 1 else 's'}"
    return out
