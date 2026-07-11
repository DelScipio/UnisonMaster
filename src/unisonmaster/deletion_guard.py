"""Deletion guard: parse held deletions and build the reruns that resolve them.

Syncs run with -nodeletion on both roots (see unison_cmd.deletion_guard_args),
so unison never propagates a deletion by itself; it lists each held item as
    skipped: <path> (would delete a file with nodeletion or nodeletionpartial set)
and exits 1, while everything else syncs normally.  A replica whose root was
completely emptied makes unison abort (exit 3, confirmbigdel) before planning
anything.  Verified with unison 2.54.0.
"""

import os
import re

from .unison_cmd import common_args, roots

_SKIPPED_DELETE_RE = re.compile(r"^\s*skipped: (.+) \(would delete .*\)\s*$")
_WIPE_SNIPPET = "has been completely emptied"


def skipped_deletion_path(line: str) -> str | None:
    m = _SKIPPED_DELETE_RE.match(line)
    return m.group(1) if m else None


def parse_skipped_deletions(text: str) -> list[str]:
    out: list[str] = []
    for line in text.splitlines():
        path = skipped_deletion_path(line)
        if path is not None and path not in out:
            out.append(path)
    return out


def is_replica_wipe(text: str) -> bool:
    return _WIPE_SNIPPET in text


def deletion_direction(local_root: str, rel: str) -> str:
    """Which side deleted the item: it still exists on the other one."""
    return "remote" if os.path.lexists(os.path.join(local_root, rel)) else "local"


def _base_args(profile: dict) -> list[str]:
    return roots(profile) + ["-batch", "-auto"] + common_args(profile)


def apply_deletion_args(profile: dict, rels: list[str]) -> list[str]:
    """Propagate held deletions: rerun without -nodeletion, limited to rels."""
    args = _base_args(profile)
    for rel in rels:
        args += ["-path", rel]
    return args


def restore_args(profile: dict, direction: str, rels: list[str]) -> list[str]:
    """Copy held items back from the side that still has them."""
    the_roots = roots(profile)
    force = the_roots[0] if direction == "remote" else the_roots[1]
    args = _base_args(profile) + ["-force", force]
    for rel in rels:
        args += ["-path", rel]
    return args


def wipe_recovery_args(profile: dict, survivor_root: str) -> list[str]:
    """Re-populate the emptied replica from the surviving one."""
    return _base_args(profile) + ["-force", survivor_root]


def wipe_delete_all_args(profile: dict) -> list[str]:
    """One-shot rerun that lets the whole-replica deletion through."""
    return roots(profile) + ["-batch", "-auto", "-confirmbigdel=false"] + common_args(profile)
