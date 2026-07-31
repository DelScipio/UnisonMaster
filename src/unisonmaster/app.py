"""Application bootstrap."""

import sys

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from .config import APP_ICON_SVG, ensure_assets
from .icons import ensure_icons
from .main_window import MainWindow
from .style import build_style
from .unison_cmd import sweep_stale_wrappers


def main() -> None:
    app = QApplication(sys.argv)
    ensure_assets()
    ensure_icons()
    sweep_stale_wrappers()
    icon = QIcon(str(APP_ICON_SVG))
    app.setWindowIcon(icon)
    app.setStyleSheet(build_style())
    win = MainWindow()
    win.setWindowIcon(icon)
    win.show()
    sys.exit(app.exec())
