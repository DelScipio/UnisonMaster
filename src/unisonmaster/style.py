"""Application-wide dark theme (QSS)."""

from .config import CHECK_SVG

STYLE = """
QWidget { background: #1e2126; color: #e6e9ee; font-size: 13px; }
QLabel { background: transparent; }
QLabel#subtle { color: #8b93a1; }
QLabel#pairname { font-weight: bold; }
QLabel#banner {
    background: #3a2a1a; color: #f0a24b; border: 1px solid #6b4a24;
    border-radius: 6px; padding: 8px 10px;
}
QLabel#preview {
    background: #14161a; color: #7ec8ff; border: 1px solid #2b3138;
    border-radius: 6px; padding: 8px 10px;
    font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace;
}
QPushButton {
    background: #2e343c; border: 1px solid #3a414b; border-radius: 6px;
    padding: 6px 14px;
}
QPushButton:hover { background: #39414c; }
QPushButton:pressed { background: #262b31; }
QPushButton:focus, QCheckBox:focus::indicator { border-color: #7ec8ff; }
QPushButton:disabled { color: #6b7280; background: #262a30; }
QPushButton#chip {
    padding: 3px 10px; border-radius: 11px; background: #2a3038; font-size: 12px;
}
QPushButton#chip:hover { background: #2f6feb; border-color: #2f6feb; color: white; }
QListWidget {
    background: #14161a; border: 1px solid #2b3138; border-radius: 6px;
    font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace; font-size: 12px;
}
QListWidget::item { padding: 3px 6px; }
QListWidget::item:selected { background: #2f6feb; }
QRadioButton { spacing: 8px; background: transparent; }
QRadioButton::indicator {
    width: 13px; height: 13px; border: 2px solid #454d58;
    border-radius: 8px; background: #14161a;
}
QRadioButton::indicator:checked { background: #e6e9ee; border-color: #2f6feb; }
QCheckBox { background: transparent; }
QCheckBox::indicator {
    width: 17px; height: 17px; border: 1px solid #454d58;
    border-radius: 5px; background: #14161a;
}
QCheckBox::indicator:hover { border-color: #2f6feb; }
QCheckBox::indicator:checked {
    background: #2f6feb; border-color: #2f6feb; image: url(@CHECK@);
}
QPushButton#accent { background: #2f6feb; border-color: #2f6feb; color: white; }
QPushButton#accent:hover { background: #3d7ef5; }
QPushButton#watch:checked { background: #2f9e44; border-color: #2f9e44; color: white; }
QPushButton#danger:hover { background: #b03040; border-color: #b03040; color: white; }
QFrame#card {
    background: #262b31; border: 1px solid #333a43; border-radius: 10px;
}
QLineEdit, QSpinBox, QComboBox {
    background: #14161a; border: 1px solid #2b3138; border-radius: 6px;
    padding: 5px 8px; selection-background-color: #2f6feb;
}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus { border-color: #2f6feb; }
QComboBox QAbstractItemView {
    background: #262b31; border: 1px solid #333a43;
    selection-background-color: #2f6feb;
}
QPlainTextEdit {
    background: #14161a; color: #c8d0da; border: 1px solid #2b3138;
    border-radius: 8px; padding: 6px;
    font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace; font-size: 12px;
}
QScrollArea { border: none; }
QScrollBar:vertical {
    background: #1a1d21; width: 10px; margin: 2px; border-radius: 3px;
}
QScrollBar:horizontal {
    background: #1a1d21; height: 10px; margin: 2px; border-radius: 3px;
}
QScrollBar::handle {
    background: #3a414b; border-radius: 3px;
}
QScrollBar::handle:vertical { min-height: 30px; }
QScrollBar::handle:horizontal { min-width: 30px; }
QScrollBar::handle:hover { background: #4d5866; }
QScrollBar::handle:pressed { background: #2f6feb; }
QScrollBar::add-line, QScrollBar::sub-line {
    width: 0; height: 0; background: none; border: none;
}
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QProgressBar {
    background: #14161a; border: 1px solid #2b3138; border-radius: 4px;
    text-align: center; font-size: 11px; color: #e6e9ee;
}
QProgressBar::chunk { background: #2f6feb; border-radius: 3px; }
QStatusBar { background: #1a1d21; }
QStatusBar::item { border: none; }
QSplitter::handle { background: #1e2126; }
QSplitter::handle:hover { background: #2f6feb; }
QToolTip { background: #262b31; color: #e6e9ee; border: 1px solid #333a43; }
QPushButton#iconbtn {
    background: transparent; border: 1px solid transparent;
    border-radius: 6px; padding: 4px 6px;
}
QPushButton#iconbtn:hover { background: #333a43; border-color: #3a414b; }
QPushButton#iconbtn::menu-indicator { image: none; width: 0; }
QFrame#stripe { border: none; }
QMenu {
    background: #2b3138; border: 1px solid #3a414b; border-radius: 8px;
    padding: 5px 0;
}
/* styling ::item padding stops Qt reserving its own icon column, so the
   column has to be reserved here (left padding) and the icon positioned
   inside it (::icon left) — otherwise icons sit flush against the border
   while the labels keep their own indent */
QMenu::item { padding: 6px 18px 6px 38px; }
QMenu::item:selected { background: #2f6feb; }
QMenu::icon { left: 13px; }
QMenu::separator { height: 1px; background: #3a414b; margin: 4px 12px; }
"""


def fit_height(window) -> None:
    """Grow a window for its wrapped text; Qt does that only for child widgets."""
    layout = window.layout()
    layout.activate()
    window.resize(window.width(), max(
        window.height(), layout.totalHeightForWidth(window.width())))


def build_style() -> str:
    """Return the stylesheet with runtime asset paths resolved."""
    return STYLE.replace("@CHECK@", CHECK_SVG.as_posix())
