"""Application bootstrap."""

import fcntl
import signal
import sys

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

from . import config
from .config import ensure_assets
from .icons import ensure_icons
from .main_window import MainWindow
from .style import build_style
from .unison_cmd import add_user_bin_to_path, sweep_stale_wrappers

# docker stop and systemd kill a program that takes much longer than this
SIGNAL_GRACE_MS = 8000


def lock_instance():
    """The open lock file if this is the only running UnisonMaster, None if
    there is another. The kernel drops the lock however the process ends, so
    a crash leaves nothing to clean up."""
    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    handle = open(config.CONFIG_DIR / "instance.lock", "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    except OSError:
        pass  # a file system without locks: better two windows than none
    return handle


def _socket_name() -> str:
    return str(config.CONFIG_DIR / "instance.sock")


def show_other_instance() -> bool:
    """Ask the running UnisonMaster to come to the front."""
    socket = QLocalSocket()
    socket.connectToServer(_socket_name())
    return socket.waitForConnected(2000)


def listen_for_others(win: MainWindow) -> QLocalServer:
    server = QLocalServer(win)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    QLocalServer.removeServer(_socket_name())  # left by a crash; we hold the lock

    def on_connection():
        server.nextPendingConnection().deleteLater()
        win.bring_to_front()

    server.newConnection.connect(on_connection)
    server.listen(_socket_name())
    return server


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("UnisonMaster")
    # the window may be hidden in the tray; MainWindow quits explicitly
    app.setQuitOnLastWindowClosed(False)
    lock = lock_instance()
    if lock is None:
        if not show_other_instance():
            QMessageBox.information(
                None, "UnisonMaster", "UnisonMaster is already running.")
        return
    add_user_bin_to_path()
    ensure_assets()
    ensure_icons()
    sweep_stale_wrappers()
    icon = QIcon(str(config.APP_ICON_SVG))
    app.setWindowIcon(icon)
    app.setStyleSheet(build_style())
    win = MainWindow()
    win.setWindowIcon(icon)
    listen_for_others(win)

    # logout, container stop, Ctrl+C: let unison finish cleanly
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, lambda *_: win.shutdown(SIGNAL_GRACE_MS))
    ticker = QTimer(win)  # Python only runs signal handlers between bytecodes
    ticker.start(500)
    ticker.timeout.connect(lambda: None)

    win.show()
    QTimer.singleShot(0, win.start_autostart)
    code = app.exec()
    lock.close()
    sys.exit(code)
