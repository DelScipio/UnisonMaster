"""The whole program as a process of its own: one instance, autostart and a
clean end. It gets a temporary home and the fake ssh of the lab fixture."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest


def _wait(condition, timeout=20.0):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out waiting"
        time.sleep(0.05)


@pytest.fixture
def home():
    # not under tmp_path: socket paths are limited to some 100 characters
    with tempfile.TemporaryDirectory(prefix="um") as folder:
        yield Path(folder)


@pytest.fixture
def launch(lab, home):
    config = home / ".config/UnisonMaster"
    config.mkdir(parents=True)
    env = {**os.environ, "HOME": str(home), "QT_QPA_PLATFORM": "offscreen"}
    started = []

    def run(profiles=()):
        (config / "profiles.json").write_text(json.dumps(list(profiles)))
        proc = subprocess.Popen([sys.executable, "-m", "unisonmaster"], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        started.append(proc)
        return proc

    yield run
    for proc in started:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def _children(pid):
    return subprocess.run(["pgrep", "-P", str(pid), "unison"],
                          capture_output=True, text=True).stdout.split()


def test_autostart_syncs_and_sigterm_ends_cleanly(lab, launch):
    (lab.a / "f").write_text("1")
    app = launch([{**lab.profile, "autostart": True}])
    _wait(lambda: (lab.b / "f").exists())
    assert _children(app.pid)
    unison = _children(app.pid)[0]
    app.send_signal(signal.SIGTERM)
    assert app.wait(15) == 0
    assert not os.path.exists(f"/proc/{unison}")


def test_without_autostart_nothing_runs(lab, launch, home):
    (lab.a / "f").write_text("1")
    app = launch([lab.profile])
    _wait(lambda: (home / ".config/UnisonMaster/instance.sock").exists())
    time.sleep(1)
    assert not _children(app.pid) and not (lab.b / "f").exists()


def test_second_instance_hands_over_and_leaves(launch, home):
    sock = home / ".config/UnisonMaster/instance.sock"
    first = launch()
    _wait(sock.exists)
    second = launch()
    assert second.wait(15) == 0
    assert first.poll() is None
    # a crash must not lock the user out
    first.kill()
    first.wait()
    third = launch()
    time.sleep(2)
    assert third.poll() is None


def test_other_instance_brings_the_window_back(qapp, home, monkeypatch, wait_until):
    import unisonmaster.app as app
    from unisonmaster import config
    from unisonmaster.main_window import MainWindow

    monkeypatch.setattr(config, "CONFIG_DIR", home)
    lock = app.lock_instance()
    assert lock and app.lock_instance() is None
    win = MainWindow()
    server = app.listen_for_others(win)
    assert win.isHidden()
    assert app.show_other_instance()
    wait_until(win.isVisible)
    server.close()
    win.deleteLater()
    lock.close()
    again = app.lock_instance()
    assert again
    again.close()
