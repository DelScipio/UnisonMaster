"""Form checks, ignore presets, repository detection and the server probe."""

import os
import subprocess

import pytest

import unisonmaster.pair_check as pc
import unisonmaster.unison_cmd as uc

PAIR = {"local": "/data/docs", "host": "example", "user": "dev", "port": 22,
        "remote": "/srv/docs"}


def check(others=(), **changes):
    return pc.check_pair({**PAIR, **changes}, list(others))


def test_a_normal_pair_passes():
    assert check() == ([], [])
    assert check(remote="Documents/docs", host="192.168.1.2") == ([], [])
    assert check(host="[fe80::1]") == ([], [])


@pytest.mark.parametrize("changes", [
    {"local": ""}, {"local": "docs"}, {"host": ""}, {"user": ""}, {"remote": ""},
    {"host": "dev@example"}, {"host": "ssh://example"}, {"host": "example:2222"},
    {"host": "-oProxyCommand=x"}, {"user": "-x"}, {"user": "a b"},
    {"remote": "~other/docs"}, {"remote": "ssh://example/docs"},
    {"local": "/"}, {"local": "/etc"}, {"local": "/usr/"}, {"remote": "/"},
    {"remote": "/home"}, {"local": "/proc/1"},
    {"host": "localhost", "remote": "/data/docs/inner"},
])
def test_unusable_pairs_are_refused(changes):
    assert check(**changes)[0]


def test_a_file_is_not_a_folder(tmp_path):
    (tmp_path / "f").write_text("")
    assert "is a file" in check(local=str(tmp_path / "f"))[0][0]


def test_home_and_its_parents_need_a_yes(monkeypatch):
    monkeypatch.setenv("HOME", "/people/me")
    assert "whole home folder" in check(local="/people/me")[1][0]
    assert "whole home folder" in check(local="/people")[1][0]
    assert check(local="/people/me/docs") == ([], [])
    assert "whole home folder of dev" in check(remote=".")[1][0]


def test_duplicates_are_refused_and_overlaps_need_a_yes():
    other = {**PAIR, "name": "Docs"}
    assert "already syncs" in check([other])[0][0]
    assert "already syncs" in check([other], remote="/srv/docs/")[0][0]
    errors, warnings = check([other], remote="/srv/docs/inner", local="/data/x")
    assert not errors and "overlaps" in warnings[0]
    assert check([other], remote="/srv/docs2", local="/data/x") == ([], [])
    # the same local folder to two servers is a legitimate star
    assert check([other], host="elsewhere") == ([], [])


# ---------- ignores ----------


def test_bad_patterns_are_the_ones_unison_refuses(lab):
    lines = ["Name *.tmp", "Path a/b", "BelowPath a", "Regex a.*", "*.log", "name x"]
    bad = pc.bad_patterns(lines)
    assert bad == ["*.log", "name x"]
    for line in lines:
        code, out = lab.run([*uc.roots(lab.profile), "-batch", "-ignore", line])
        assert (code == 3) == (line in bad), (line, out)


def test_code_preset_skips_leftovers_and_keeps_sources(lab):
    skipped = ["node_modules/x", ".venv/x", ".venv312/x", "p/__pycache__/x", "p/a.pyc",
               ".git/index.lock", ".git/objects/ab/tmp_obj_1", ".git/objects/pack/tmp_pack_1"]
    kept = ["uv.lock", ".env", "db.sqlite", "build/pdf.js", "lib/x", "dist/x", "app.log",
            ".git/HEAD", ".git/objects/ab/cd", ".git/worktrees/w/gitdir", "tmp_obj_1"]
    for name in skipped + kept:
        path = lab.a / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    lab.profile["ignores"] = pc.CODE_PRESET
    assert lab.run(uc.build_argv(lab.profile))[0] == 0
    assert sorted(lab.tree(lab.b)) == sorted(kept)


def test_worktree_patterns_leave_the_rest_of_git(lab):
    for name in (".git/HEAD", ".git/worktrees/w/gitdir", "p/.git/worktrees/w/gitdir",
                 ".claude/worktrees/w/f", ".claude/settings.json", "worktrees/f"):
        path = lab.a / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    lab.profile["ignores"] = pc.GIT_WORKTREES
    assert lab.run(uc.build_argv(lab.profile))[0] == 0
    assert set(lab.tree(lab.b)) == {".git/HEAD", ".claude/settings.json", "worktrees/f"}


def test_find_git_repos(tmp_path):
    for name in ("one/.git", "deep/two/.git", "node_modules/x/.git", "one/inner/.git",
                 "a/b/c/d/e/.git", "plain"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "linked").mkdir()
    (tmp_path / "linked/.git").write_text("gitdir: elsewhere")
    assert pc.find_git_repos(str(tmp_path)) == ["linked", "one", "deep/two"]
    assert pc.find_git_repos(str(tmp_path / "one")) == ["."]
    assert pc.find_git_repos(str(tmp_path / "missing")) == []
    assert pc.find_git_repos(str(tmp_path), seconds=-1) == []


# ---------- probe ----------


def probe(lab, env=None, **changes):
    profile = {**lab.profile, **changes}
    done = subprocess.run([lab.ssh, "dev@example", pc.probe_command(profile)],
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, env=env)
    return pc.read_probe(done.stdout, profile, uc.local_unison_version(), True)


def test_probe_of_a_working_server(lab):
    result = probe(lab)
    assert {level for level, _ in result} == {"ok"}
    assert any("exists and can be written" in text for _, text in result)


def test_probe_changes_nothing(lab):
    probe(lab, remote=str(lab.b / "new"))
    assert list(lab.b.iterdir()) == [] and list(lab.remote_home.iterdir()) == []


@pytest.mark.parametrize("remote,level,words", [
    ("new folder", "warn", "first sync creates it"),
    ("f'ile", "error", "is a file"),
    ("no/such", "error", "does not exist"),
])
def test_probe_of_the_folder(lab, remote, level, words):
    (lab.b / "f'ile").write_text("")
    result = probe(lab, remote=f"{lab.b}/{remote}")
    assert any(lv == level and words in text for lv, text in result), result


def test_probe_of_a_path_relative_to_the_home(lab):
    (lab.remote_home / "docs").mkdir()
    assert any("docs exists" in text for _, text in probe(lab, remote="docs"))


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_probe_of_a_read_only_folder(lab):
    lab.b.chmod(0o555)
    try:
        assert any(lv == "error" and "not allowed to write" in t for lv, t in probe(lab))
        assert not any(lv == "error" for lv, _ in probe(lab, direction="to_local"))
    finally:
        lab.b.chmod(0o755)


def test_probe_in_a_sandbox_with_only_a_shell(lab, tmp_path):
    bare = tmp_path / "bare"
    bare.mkdir()
    os.symlink("/bin/sh", bare / "sh")
    result = probe(lab, env={**os.environ, "PATH": str(bare)})
    assert any("Unison was not found on example" in text for _, text in result)
    assert any("exists and can be written" in text for _, text in result)


@pytest.mark.parametrize("out,words", [
    ("ssh: connect to host example port 22: Connection refused\n", "offline or out of reach"),
    ("dev@example: Permission denied (publickey).\n", "example"),
    ("Host key verification failed.\n", "identity of example changed"),
    ("", "no answer"),
])
def test_probe_that_did_not_get_in(out, words):
    [(level, text)] = pc.read_probe(out, PAIR, "unison version 2.54.0", True)
    assert level == "error" and words in text


@pytest.mark.parametrize("there,ok", [
    ("2.54.0", True), ("2.52.1", True), ("2.51.5", False), (None, False)])
def test_version_compatibility(there, ok):
    line = f"um-unison unison version {there}" if there else "um-nounison"
    out = f"um-login\n{line}\num-fsmonitor\num-folder-ok\n"
    result = pc.read_probe(out, PAIR, "unison version 2.54.0 (ocaml 5)", True)
    assert any(level == "error" for level, _ in result) != ok
