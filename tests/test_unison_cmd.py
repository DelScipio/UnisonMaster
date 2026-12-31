"""Unison/ssh command builders: flags, settings toggles, sshpass handling."""

import os
import stat as stat_mod
from pathlib import Path

import pytest

import unisonmaster.unison_cmd as uc
from unisonmaster.config import DEFAULT_SETTINGS

PROFILE = {
    "name": "Docs",
    "local": "/home/x/Docs",
    "user": "dev",
    "host": "example",
    "port": 2222,
    "remote": "/srv/docs",
    "ignores": [],
}


@pytest.fixture
def settings(tmp_path, monkeypatch):
    """Controllable settings dict + ControlMaster sockets under tmp_path."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    current = dict(DEFAULT_SETTINGS)
    monkeypatch.setattr(uc, "load_settings", lambda: current)
    return current


def sshargs(args: list[str]) -> str:
    return args[args.index("-sshargs") + 1]


def test_roots(settings):
    assert uc.roots(PROFILE) == [
        "/home/x/Docs",
        "ssh://dev@example:2222//srv/docs",
    ]


def test_common_args_always_present_options(settings):
    args = uc.common_args(PROFILE)
    assert args[0] == "-times"
    opts = sshargs(args)
    assert "-o StrictHostKeyChecking=accept-new" in opts
    assert "-o ControlMaster=auto" in opts
    assert "-o ControlPersist=600" in opts
    assert "-o ServerAliveInterval=10" in opts
    assert "-o ServerAliveCountMax=3" in opts


def test_control_path_has_no_spaces(settings):
    # unison splits -sshargs on whitespace: a socket path with a space breaks it
    opts = sshargs(uc.common_args(PROFILE))
    control = [o for o in opts.split(" -o ") if "ControlPath" in o]
    assert control and " " not in control[0]


def test_ssh_base_options_has_shared_master_opts(settings):
    opts = uc.ssh_base_options(settings)
    assert "ControlMaster=auto" in opts
    assert any(o.startswith("ControlPath=") for o in opts)
    assert "ControlPersist=600" in opts
    assert "ServerAliveInterval=10" in opts
    assert "ServerAliveCountMax=3" in opts
    assert "StrictHostKeyChecking=accept-new" in opts


def test_ssh_base_options_honors_cipher_and_compression_toggles(settings):
    settings["fast_ciphers"] = False
    settings["ssh_compression"] = True
    opts = uc.ssh_base_options(settings)
    assert not any(o.startswith("Ciphers=") for o in opts)
    assert "Compression=yes" in opts


def test_ssh_options_string_matches_base_list(settings):
    assert uc._ssh_options(settings) == " ".join(uc.ssh_base_options(settings))


def test_fast_ciphers_toggle(settings):
    assert "-o Ciphers=^aes128-gcm" in sshargs(uc.common_args(PROFILE))
    settings["fast_ciphers"] = False
    assert "Ciphers" not in sshargs(uc.common_args(PROFILE))


def test_compression_toggle(settings):
    assert "Compression" not in sshargs(uc.common_args(PROFILE))
    settings["ssh_compression"] = True
    assert "-o Compression=yes" in sshargs(uc.common_args(PROFILE))


def test_maxthreads_from_settings(settings):
    settings["max_threads"] = 7
    args = uc.common_args(PROFILE)
    assert args[args.index("-maxthreads") + 1] == "7"


def test_copythreshold_only_with_large_file_resume(settings):
    assert "-copythreshold" not in uc.common_args(PROFILE)
    settings["large_file_resume"] = True
    settings["large_file_threshold_mb"] = 100
    args = uc.common_args(PROFILE)
    assert args[args.index("-copythreshold") + 1] == "102400"  # MB -> KB


def test_servercmd_only_when_set(settings):
    assert "-servercmd" not in uc.common_args(PROFILE)
    args = uc.common_args({**PROFILE, "servercmd": "/opt/bin/unison"})
    assert args[args.index("-servercmd") + 1] == "/opt/bin/unison"


def test_ignore_flag_per_pattern(settings):
    profile = {**PROFILE, "ignores": ["Name *.tmp", "Path build"]}
    args = uc.common_args(profile)
    assert args.count("-ignore") == 3  # 2 profile + 1 reserved backup prefix
    assert "Name *.tmp" in args and "Path build" in args


def test_no_password_still_gets_stderr_isolating_wrapper(settings):
    env, extra, wrapper = uc.process_env_and_sshcmd(PROFILE)
    try:
        assert extra == ["-sshcmd", wrapper]
        assert not env.contains("SSHPASS")
        content = Path(wrapper).read_text()
        assert 'ssh "$@" 2>/proc/self/fd/2' in content
        assert "sshpass" not in content
        mode = stat_mod.S_IMODE(os.stat(wrapper).st_mode)
        assert mode & stat_mod.S_IXUSR  # wrapper must be executable
    finally:
        uc.cleanup_wrapper(wrapper)
    assert not Path(wrapper).exists()


def test_password_goes_through_sshpass_env_never_argv(settings):
    profile = {**PROFILE, "password": "s3cret"}
    env, extra, wrapper = uc.process_env_and_sshcmd(profile)
    try:
        assert env.value("SSHPASS") == "s3cret"
        assert extra == ["-sshcmd", wrapper]
        assert "s3cret" not in " ".join(extra)
        content = Path(wrapper).read_text()
        assert 'sshpass -e ssh "$@" 2>/proc/self/fd/2' in content
        mode = stat_mod.S_IMODE(os.stat(wrapper).st_mode)
        assert mode & stat_mod.S_IXUSR  # wrapper must be executable
    finally:
        uc.cleanup_wrapper(wrapper)
    assert not Path(wrapper).exists()


def test_wrapper_gives_ssh_a_private_stderr_description(settings, tmp_path):
    """OpenSSH sets O_NONBLOCK on its std fds during a session; O_NONBLOCK is
    a property of the open file description, so with a shared stderr it flips
    unison's own stdout and crashes it (Sys_blocked_io, unison issue #605).
    The wrapper must hand ssh a separate description on the same pipe."""
    import fcntl
    import subprocess

    fake_ssh = tmp_path / "ssh"
    fake_ssh.write_text(
        "#!/usr/bin/env python3\n"
        "import fcntl, os\n"
        "fcntl.fcntl(2, fcntl.F_SETFL, fcntl.fcntl(2, fcntl.F_GETFL) | os.O_NONBLOCK)\n"
        "os.write(2, b'fake ssh stderr\\n')\n"
    )
    fake_ssh.chmod(0o700)

    _env, _extra, wrapper = uc.process_env_and_sshcmd(PROFILE)
    r, w = os.pipe()  # stand-in for the QProcess MergedChannels pipe
    try:
        env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}")
        subprocess.run([wrapper, "example", "true"], stdout=w, stderr=w,
                       env=env, timeout=30, check=True)
        assert not fcntl.fcntl(w, fcntl.F_GETFL) & os.O_NONBLOCK
        # host-key-change detection parses ssh's stderr from the merged
        # output, so the private description must feed the same pipe
        os.close(w)
        w = -1
        pipe_out = open(r, "rb")
        r = -1  # ownership passed to pipe_out
        with pipe_out:
            assert pipe_out.read() == b"fake ssh stderr\n"
    finally:
        for fd in (r, w):
            if fd != -1:
                os.close(fd)
        uc.cleanup_wrapper(wrapper)


def test_cleanup_wrapper_tolerates_none_and_missing(settings):
    uc.cleanup_wrapper(None)
    uc.cleanup_wrapper("/nonexistent/wrapper.sh")  # must not raise


def test_deletion_guard_on_by_default_covers_both_exact_roots(settings):
    # the -nodeletion argument must match a root string verbatim,
    # otherwise unison dies with "not uniquely identifying one of the
    # current roots" (exit 3)
    assert uc.deletion_guard_args(PROFILE) == [
        "-nodeletion", "/home/x/Docs",
        "-nodeletion", "ssh://dev@example:2222//srv/docs",
    ]


def test_deletion_guard_off_yields_no_flags(settings):
    settings["deletion_guard"] = False
    assert uc.deletion_guard_args(PROFILE) == []


def test_sweep_stale_wrappers_removes_only_wrappers(tmp_path, monkeypatch):
    monkeypatch.setattr(uc.tempfile, "gettempdir", lambda: str(tmp_path))
    (tmp_path / "unison_ssh_abc.sh").write_text("#!/bin/sh\n")
    (tmp_path / "unison_ssh_def.sh").write_text("#!/bin/sh\n")
    keep = tmp_path / "important.txt"
    keep.write_text("data")
    uc.sweep_stale_wrappers()
    assert not (tmp_path / "unison_ssh_abc.sh").exists()
    assert not (tmp_path / "unison_ssh_def.sh").exists()
    assert keep.exists()


def test_sweep_stale_wrappers_never_raises_on_missing_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(uc.tempfile, "gettempdir", lambda: str(tmp_path / "missing"))
    uc.sweep_stale_wrappers()  # must not raise


# ---------- build_argv ----------


def _expected(profile, watch=False, poll_fallback=False):
    """The composition build_argv replaces, spelled out longhand."""
    args = (uc.roots(profile)
            + ["-batch", "-auto"]
            + uc.deletion_guard_args(profile)
            + uc.common_args(profile))
    if watch:
        args += ["-repeat", "30" if poll_fallback else "watch"]
    return args


def test_build_argv_one_shot_matches_current_composition(settings):
    assert uc.build_argv(PROFILE) == _expected(PROFILE)


def test_build_argv_watch_uses_fsmonitor(settings):
    args = uc.build_argv(PROFILE, watch=True)
    assert args == _expected(PROFILE, watch=True)
    assert args[-2:] == ["-repeat", "watch"]


def test_build_argv_watch_poll_fallback_uses_interval(settings):
    args = uc.build_argv(PROFILE, watch=True, poll_fallback=True)
    assert args == _expected(PROFILE, watch=True, poll_fallback=True)
    assert args[-2:] == ["-repeat", "30"]


def test_build_argv_poll_fallback_ignored_without_watch(settings):
    assert "-repeat" not in uc.build_argv(PROFILE, poll_fallback=True)


def test_build_argv_without_deletion_guard_has_no_nodeletion(settings):
    settings["deletion_guard"] = False
    args = uc.build_argv(PROFILE)
    assert "-nodeletion" not in args
    assert args == _expected(PROFILE)


def test_build_argv_with_deletion_guard_covers_both_roots(settings):
    settings["deletion_guard"] = True
    args = uc.build_argv(PROFILE)
    positions = [i for i, a in enumerate(args) if a == "-nodeletion"]
    assert [args[i + 1] for i in positions] == uc.roots(PROFILE)


def test_build_argv_starts_with_the_two_roots(settings):
    assert uc.build_argv(PROFILE)[:2] == uc.roots(PROFILE)


def test_build_argv_carries_profile_ignores(settings):
    profile = {**PROFILE, "ignores": ["Name .git", "Name node_modules"]}
    args = uc.build_argv(profile)
    assert args.count("-ignore") == 3  # 2 profile + 1 reserved backup prefix
    assert "Name .git" in args
    assert f"Name {uc.BACKUP_PREFIX}*" in args


def test_build_argv_never_auto_resolves_conflicts(settings):
    # files changed on both sides must skip to the Conflicts dialog, never
    # silently take the newer side: no -prefer flag on the sync path
    assert "-prefer" not in uc.build_argv(PROFILE)
    assert "-prefer" not in uc.build_argv(PROFILE, watch=True, poll_fallback=True)


def test_build_argv_carries_no_remote_breaking_absolute_paths(settings):
    # a central -backupdir would be interpreted on the remote host; routine
    # syncs must not send any such path
    assert "-backupdir" not in uc.build_argv(PROFILE)


def test_backup_args_keep_copies_out_of_the_synced_folders():
    args = uc.backup_args(PROFILE)
    assert "-copyonconflict" not in args  # leaves copies that sync to both sides
    assert args[args.index("-backuploc") + 1] == "central"
    # an absolute path would be taken as one of the server's own
    assert args[args.index("-backupdir") + 1].startswith(".unison/backup-")
    assert "$VERSION" in args[args.index("-backupprefix") + 1]  # unison exits 3 without it


def test_control_dir_skips_folders_that_cannot_share_a_connection(tmp_path, monkeypatch):
    # Unraid's user shares: the socket is created, but nobody can connect to it
    real = uc._holds_sockets
    assert real(tmp_path) and not list(tmp_path.iterdir())
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "share"))
    monkeypatch.setattr(uc, "CONFIG_DIR", tmp_path / "share" / "config")
    monkeypatch.setattr(uc.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(uc, "_holds_sockets", lambda p: "share" not in p.parts and real(p))
    chosen = uc._control_dir()
    assert chosen.parent == tmp_path and chosen.stat().st_mode & 0o777 == 0o700


def test_each_pair_has_its_own_backup_folder():
    one = uc.backup_dir(PROFILE)
    assert one == uc.backup_dir({**PROFILE, "name": "Renamed", "ignores": ["Name x"]})
    assert one != uc.backup_dir({**PROFILE, "remote": PROFILE["remote"] + "2"})
    odd = uc.backup_dir({**PROFILE, "local": "/x/Fotos & vídeos/"})
    assert odd.isascii() and " " not in odd and odd.count("/") == 1
