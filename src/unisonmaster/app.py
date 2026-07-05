"""Application bootstrap."""

import sys

from PySide6.QtWidgets import QApplication

from .config import ensure_assets
from .main_window import MainWindow
from .style import build_style


def main() -> None:
    app = QApplication(sys.argv)
    ensure_assets()
    app.setStyleSheet(build_style())
    win = MainWindow()
    win.show()
    sys.exit(app.exec())
