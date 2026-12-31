import os
import shutil
import subprocess
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# config paths and generated icons derive from the home at import time
_home = tempfile.TemporaryDirectory(prefix="um-tests")
os.environ["HOME"] = _home.name

import pytest
from PySide6.QtWidgets import QApplication


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def _own_config(tmp_path, monkeypatch):
    """No test may read or write the real configuration."""
    import unisonmaster.config as config
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config/profiles.json")
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "config/settings.json")


# Stands in for ssh: drops the options and runs the "remote" command here,
# with its own HOME, so real unison client/server runs need no sshd.
# $FAKE_SSH_FAIL holds a file: while it exists the "server" is unreachable
# and its text is what ssh prints.
FAKE_SSH = """#!/bin/sh
[ -e "$FAKE_SSH_FAIL" ] && { cat "$FAKE_SSH_FAIL" >&2; exit 255; }
host=
while [ $# -gt 0 ]; do
  case "$1" in
    -o|-p|-l|-e) shift 2;;
    -*) shift;;
    *) [ -n "$host" ] && break; host=$1; shift;;
  esac
done
export HOME="$FAKE_REMOTE_HOME" UNISON="$FAKE_REMOTE_HOME/.unison"
cd "$HOME" && exec sh -c "$*"
"""


class Lab:
    """One throwaway pair (a = local, b = "remote") driven by real unison."""

    def __init__(self, tmp_path, monkeypatch):
        self.a, self.b = tmp_path / "a", tmp_path / "b"
        self.remote_home = tmp_path / "remote-home"
        self.fail_file = tmp_path / "offline"
        self.home = tmp_path / "home"
        bin_dir = tmp_path / "bin"
        for d in (self.a, self.b, self.remote_home, bin_dir, tmp_path / "home"):
            d.mkdir()
        ssh = bin_dir / "ssh"
        ssh.write_text(FAKE_SSH)
        ssh.chmod(0o755)
        monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.setenv("UNISON", str(tmp_path / "unison"))
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
        monkeypatch.setenv("FAKE_REMOTE_HOME", str(self.remote_home))
        monkeypatch.setenv("FAKE_SSH_FAIL", str(self.fail_file))
        # on a computer without free inotify watchers a watch polls instead,
        # and has to notice changes within wait_until's patience
        import unisonmaster.unison_cmd as uc
        monkeypatch.setattr(uc, "POLL_INTERVAL_SEC", 1)
        self.ssh = str(ssh)
        self.profile = {
            "name": "Lab", "local": str(self.a), "user": "dev", "host": "example",
            "port": 22, "remote": str(self.b), "ignores": [],
        }

    def run(self, args):
        """Run unison with args to completion, from the home folder like the
        app does; returns (exit code, output)."""
        (self.home / ".unison").mkdir(exist_ok=True)
        done = subprocess.run(
            ["unison", *args, "-sshcmd", self.ssh], cwd=self.home, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)
        return done.returncode, done.stdout

    def kept(self, side):
        """{relative path: content} of the versions a side ("a" or "b") lost."""
        homes = [self.home, self.home.parent] if side == "a" else [self.remote_home]
        found = {}
        for home in homes:
            for folder in [*home.glob(".unison/backup*"), *home.glob("unison/backup*")]:
                found.update(self.tree(folder))
        return found

    @staticmethod
    def tree(root):
        """{relative path: content} of every regular file under root."""
        return {str(p.relative_to(root)): p.read_text(errors="replace")
                for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture
def lab(tmp_path, monkeypatch):
    if not shutil.which("unison"):
        pytest.skip("unison is not installed")
    return Lab(tmp_path, monkeypatch)


@pytest.fixture
def wait_until(qapp):
    def wait(condition, timeout=15.0):
        deadline = time.monotonic() + timeout
        while not condition():
            assert time.monotonic() < deadline, "timed out waiting"
            qapp.processEvents()
            time.sleep(0.01)
    return wait


class CloudLab:
    """A throwaway cloud pair: real rclone, with an account that is a folder."""

    def __init__(self, tmp_path):
        import unisonmaster.rclone_cmd as rc
        self.a, self.cloud = tmp_path / "a", tmp_path / "cloud"
        self.b = self.cloud / "My Stuff"
        self.a.mkdir()
        self.cloud.mkdir()
        self.backups = self.cloud / rc.BACKUPS
        rc.config_file().parent.mkdir(parents=True)
        rc.config_file().write_text(
            f"[Google Drive]\ntype = alias\nremote = {self.cloud}\ntoken = x\n")
        self.profile = {
            "name": "Lab", "local": str(self.a), "cloud": "Google Drive",
            "remote": "My Stuff", "ignores": ["Name skip"],
        }

    tree = staticmethod(Lab.tree)


@pytest.fixture
def cloud_lab(tmp_path, monkeypatch):
    import unisonmaster.rclone_cmd as rc
    if not rc.find_rclone():
        pytest.skip("rclone is not installed")
    monkeypatch.setattr(rc, "alto_databases", lambda: [])
    return CloudLab(tmp_path)
