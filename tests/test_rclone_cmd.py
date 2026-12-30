"""rclone helpers: accounts, ignores, argv, log lines and failure reasons."""

import json
import sqlite3
import stat

import pytest

import unisonmaster.config as config
import unisonmaster.rclone_cmd as rc
from unisonmaster.pair_check import CODE_PRESET, GIT_WORKTREES, check_pair

PAIR = {"name": "Docs", "local": "/data/docs", "cloud": "Google Drive",
        "remote": "Docs", "ignores": []}


def _line(msg, level="info", **more):
    return json.dumps({"level": level, "msg": msg, **more})


# ---------- accounts ----------

def test_an_account_counts_once_it_is_signed_in():
    rc.save_account("Google Drive", "drive", "id%1", "secret")
    assert rc.accounts() == {}
    path = rc.config_file()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    path.write_text(path.read_text() + "token = {}\n")
    assert rc.accounts() == {"Google Drive": "drive"}
    assert rc.new_account_name("drive") == "Google Drive 2"
    assert rc.new_account_name("onedrive") == "OneDrive"


def test_signing_in_again_keeps_the_token_and_the_other_accounts():
    rc.save_account("Google Drive", "drive")
    rc.save_account("OneDrive", "onedrive")
    path = rc.config_file()
    path.write_text(path.read_text().replace("type = drive", "type = drive\ntoken = {}"))
    rc.save_account("Google Drive", "drive", "mine", "secret")
    text = path.read_text()
    assert "token = {}" in text and "client_id = mine" in text
    assert "disable_site_permission = true" in text


def test_sign_in_questions_are_answered_like_alto_does():
    assert rc.answer({"Name": "config_shared_client_id", "DefaultStr": "false"}) == "true"
    assert rc.answer({"Name": "config_change_team_drive", "DefaultStr": "false"}) == "false"
    assert rc.answer({"Name": "config_driveid", "DefaultStr": "b!site", "Examples": [
        {"Value": "b!site"}, {"Value": "ABC123"}]}) == "ABC123"
    assert rc.answer({"Name": "config_driveid", "DefaultStr": "b!x", "Examples": [
        {"Value": "b!x"}]}) == "b!x"


# ---------- ignores ----------

def test_ignores_are_translated():
    assert rc.to_filters(["Name *.tmp", "Path docs/drafts", "BelowPath old", "Regex a|b"]) == [
        "- *.tmp", "- *.tmp/**", "- /docs/drafts", "- /docs/drafts/**",
        "- /old", "- /old/**", "- /{{(?:a|b)}}", "- /{{(?:a|b)}}/**"]


@pytest.mark.parametrize("pattern", ["Regex {{x}}", "Regex (", "Nonsense x"])
def test_an_ignore_that_cannot_be_translated_is_refused(pattern):
    with pytest.raises(ValueError, match="ignore pattern"):
        rc.to_filters([pattern])


def test_presets_leave_out_the_same_files_in_rclone(cloud_lab):
    import subprocess
    keep = ["src/main.py", ".git/HEAD", "xvenv", "we_ird"]
    drop = ["p/node_modules/x/f", ".venv/f", ".git/index.lock", ".git/worktrees/q/f",
            "sub/.claude/worktrees/w/f", "a.pyc", "we[ird"]
    for rel in keep + drop:
        (cloud_lab.a / rel).parent.mkdir(parents=True, exist_ok=True)
        (cloud_lab.a / rel).write_text("x")
    filters = cloud_lab.a.parent / "filters"
    filters.write_text("\n".join(
        rc.to_filters([*CODE_PRESET, *GIT_WORKTREES, r"Name we\[ird"])))
    out = subprocess.run(
        [rc.find_rclone(), "lsf", "-R", "--files-only", str(cloud_lab.a), "--filter-from",
         str(filters), "--config", str(rc.config_file())], capture_output=True, text=True)
    assert sorted(out.stdout.split()) == sorted(keep), out.stderr


# ---------- argv and state ----------

def test_changed_ignores_forget_the_earlier_state():
    rc.prepare(PAIR, "sync")
    listing = rc.state_dir(PAIR) / "x.path1.lst"
    listing.write_text('# bisync listing v1\n-  2 - - 2026 "f"\n')
    rc.prepare(PAIR, "sync")
    assert not rc.needs_resync(PAIR)
    rc.prepare({**PAIR, "ignores": ["Name x"]}, "sync")
    assert rc.needs_resync(PAIR) and not listing.exists()


def test_a_pair_that_was_empty_is_compared_again():
    rc.prepare(PAIR, "sync")
    assert rc.needs_resync(PAIR)
    (rc.state_dir(PAIR) / "x.path1.lst").write_text("# bisync listing v1\n")
    assert rc.needs_resync(PAIR)


def test_only_reviewed_deletions_are_forced():
    assert "--force" not in rc.prepare(PAIR, "sync")
    assert "--force" in rc.prepare(PAIR, "apply")
    check = rc.prepare(PAIR, "check")
    assert "--dry-run" in check and check[:3] == ["bisync", "/data/docs", "Google Drive:Docs"]


def test_one_way_copies_from_the_source_and_keeps_what_it_overwrites():
    argv = rc.prepare({**PAIR, "direction": "to_local"}, "copy")
    assert argv[:3] == ["copy", "Google Drive:Docs", "/data/docs"]
    assert argv[argv.index("--backup-dir") + 1].startswith(str(config.CONFIG_DIR))
    argv = rc.prepare({**PAIR, "direction": "to_remote"}, "copy")
    assert argv[argv.index("--backup-dir") + 1].startswith(f"Google Drive:{rc.BACKUPS}/docs/")


# ---------- log lines ----------

@pytest.mark.parametrize("line, event", [
    (_line("Copied (new)", object="a b"), ("log", "ok", "Copied a b")),
    (_line("Moved into backup dir", object="f"),
     ("log", "warn", "Moved to the backups: f")),
    (_line("- Path1             File was deleted                            - a b", "notice"),
     ("deleted", "local", "a b")),
    (_line("- Path2             File was deleted                            - f", "notice"),
     ("deleted", "remote", "f")),
    (_line("- Path2             Queue delete                                - gd:X/a b", "notice"),
     ("queued", "local", "gd:X/a b")),
    (_line("- WARNING           New or changed in both paths                - x", "notice"),
     ("conflict", "", "x")),
    (_line("No changes found"), ("unchanged", "", "")),
    (_line("denied", "error", object="f"), ("error", "", "f: denied")),
    (_line("boom", "critical"), ("error", "", "boom")),
    ("Error: unknown flag: --recover", ("error", "", "Error: unknown flag: --recover")),
    (_line("Building Path1 and Path2 listings"), None),
    (_line("k", stats={"bytes": 0, "totalBytes": 0, "transfers": 0, "deletes": 0}),
     ("stats", 0, None)),
])
def test_log_lines(line, event):
    assert rc.read_line(line) == event


def test_progress_reads_like_the_one_of_unison():
    from unisonmaster.status_text import transfer_activity
    kind, done, (pct, detail) = rc.read_line(_line("", stats={
        "bytes": 5 * 2**20, "totalBytes": 20 * 2**20, "speed": 2.5 * 2**20, "eta": 65,
        "transfers": 3, "deletes": 1}))
    assert (kind, done, pct) == ("stats", 4, 25)
    assert transfer_activity("f", detail) == "f · 2.5 MiB/s · ETA 0:01:05"


# ---------- failures ----------

@pytest.mark.parametrize("text, kind", [
    ("couldn't fetch token: Post \"https://x\": dial tcp: lookup x: no such host", "offline"),
    ("couldn't fetch token: invalid_grant: maybe token expired?", "fix"),
    ("didn't find section in config file (\"Google Drive\")", "fix"),
    ("empty token found - please run", "fix"),
    ("Empty current Path2 listing. Cannot sync to an empty directory", "empty"),
    ("Safety abort: too many deletes (>50%, 3 of 5) on Path2", "fix"),
    ("Error: unknown flag: --recover", "fix"),
    ("something new", ""),
])
def test_failure_reasons(text, kind):
    assert rc.failure(text, PAIR)[0] == kind


# ---------- before starting ----------

def _alto(tmp_path, folder, paused):
    path = tmp_path / "alto.db"
    with sqlite3.connect(path) as db:
        db.execute("create table folders (local_path text, paused integer)")
        db.execute("insert into folders values (?, ?)", (str(folder), paused))
    return path


def test_a_folder_alto_is_syncing_is_left_alone(cloud_lab, tmp_path, monkeypatch):
    assert rc.preflight(cloud_lab.profile) is None
    db = _alto(tmp_path, cloud_lab.a.parent, 0)
    monkeypatch.setattr(rc, "alto_databases", lambda: [db])
    assert "Alto" in rc.preflight(cloud_lab.profile)
    with sqlite3.connect(db) as con:
        con.execute("update folders set paused = 1")
    assert rc.preflight(cloud_lab.profile) is None
    db.write_text("not a database")
    assert rc.preflight(cloud_lab.profile) is None


def test_preflight_names_what_is_missing(cloud_lab, monkeypatch):
    assert "does not exist" in rc.preflight({**cloud_lab.profile, "local": "/nope"})
    assert "not signed in" in rc.preflight({**cloud_lab.profile, "cloud": "Other"})
    assert "ignore pattern" in rc.preflight({**cloud_lab.profile, "ignores": ["Regex ("]})
    monkeypatch.setattr(rc, "find_rclone", lambda: "")
    assert "rclone" in rc.preflight(cloud_lab.profile)


# ---------- the form and the saved pair ----------

def test_cloud_pairs_are_checked():
    ssh = {"local": "/data/docs", "host": "h", "user": "u", "port": 22, "remote": "Docs"}
    assert check_pair(PAIR, [ssh]) == ([], [])
    assert check_pair(ssh, [PAIR]) == ([], [])
    assert check_pair({**PAIR, "cloud": ""}, [])[0]
    assert check_pair({**PAIR, "remote": ""}, [])[0]
    assert check_pair({**PAIR, "remote": "a/../.."}, [])[0]
    assert check_pair({**PAIR, "remote": f"{rc.BACKUPS}/x"}, [])[0]
    assert check_pair({**PAIR, "local": str(config.CONFIG_DIR.parent)}, [])[0]
    assert "already syncs" in check_pair(PAIR, [PAIR])[0][0]
    assert "overlaps" in check_pair({**PAIR, "remote": "Docs/in"}, [PAIR])[1][0]
    assert check_pair(PAIR, [{**PAIR, "cloud": "OneDrive"}]) == ([], [])


def test_cloud_pairs_survive_a_restart():
    config.save_profiles([PAIR])
    config._write_json(config.CONFIG_FILE, [PAIR, {**PAIR, "cloud": 3}])
    assert config.load_profiles() == [PAIR]
    assert config.skipped_profiles() == 1
