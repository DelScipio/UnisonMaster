"""Application bootstrap."""

import sys

from PySide6.QtWidgets import QApplication

from .config import ensure_assets
from .main_window import MainWindow
from .style import build_style
from .unison_cmd import sweep_stale_wrappers


def main() -> None:
    app = QApplication(sys.argv)
    ensure_assets()
    sweep_stale_wrappers()
    app.setStyleSheet(build_style())
    win = MainWindow()
    win.show()
    sys.exit(app.exec())
