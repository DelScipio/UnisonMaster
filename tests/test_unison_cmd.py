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
    assert args.count("-ignore") == 2
    assert "Name *.tmp" in args and "Path build" in args


def test_no_password_means_no_wrapper(settings):
    env, extra, wrapper = uc.process_env_and_sshcmd(PROFILE)
    assert extra == [] and wrapper is None
    assert not env.contains("SSHPASS")


def test_password_goes_through_sshpass_env_never_argv(settings):
    profile = {**PROFILE, "password": "s3cret"}
    env, extra, wrapper = uc.process_env_and_sshcmd(profile)
    try:
        assert env.value("SSHPASS") == "s3cret"
        assert extra == ["-sshcmd", wrapper]
        assert "s3cret" not in " ".join(extra)
        content = Path(wrapper).read_text()
        assert "sshpass -e ssh" in content
        mode = stat_mod.S_IMODE(os.stat(wrapper).st_mode)
        assert mode & stat_mod.S_IXUSR  # wrapper must be executable
    finally:
        uc.cleanup_wrapper(wrapper)
    assert not Path(wrapper).exists()


def test_cleanup_wrapper_tolerates_none_and_missing(settings):
    uc.cleanup_wrapper(None)
    uc.cleanup_wrapper("/nonexistent/wrapper.sh")  # must not raise
