"""The log console: an event buffer plus pair / level / substring filters.

Split out of MainWindow, which had grown a log buffer, an HTML renderer, a
keyword-based colouriser and a filter. Levels and message text now arrive
already decided from log_model; this module only renders and filters.
"""

from collections import deque
from datetime import datetime
from html import escape

from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QVBoxLayout, QWidget,
)

from .log_model import LEVEL_RANK, LogEvent

MAX_EVENTS = 5000

ALL_PAIRS = "All pairs"

# (label, minimum rank kept)
_LEVELS = (("All levels", 0), ("Warnings and errors", 1), ("Errors only", 2))

_LEVEL_COLORS = {
    "info": "#c8d0da",
    "ok": "#6fcf7f",
    "warn": "#f0a24b",
    "error": "#ff6b6b",
}

_TIME_COLOR = "#5c6570"
_COMMAND_COLOR = "#7ec8ff"

# fixed palette indexed by a stable hash of the pair name, so a pair keeps
# its colour across sessions. Six is enough to tell apart a realistic number
# of simultaneously active pairs; a collision beyond that is harmless
# because the name itself is written on every line.
_PAIR_COLORS = ("#7ec8ff", "#c58af9", "#5fd3bc", "#f5a97f", "#a6da95", "#eed49f")


class LogPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._events: deque[LogEvent] = deque(maxlen=MAX_EVENTS)

        title = QLabel("Log")
        title.setObjectName("subtle")

        self.pair_combo = QComboBox()
        self.pair_combo.addItem(ALL_PAIRS)
        self.pair_combo.currentIndexChanged.connect(self._rebuild)

        self.level_combo = QComboBox()
        for label, _rank in _LEVELS:
            self.level_combo.addItem(label)
        self.level_combo.currentIndexChanged.connect(self._rebuild)

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter…")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setMaximumWidth(220)
        self.filter_edit.textChanged.connect(self._rebuild)

        clear_btn = QPushButton("Clear")
        clear_btn.setObjectName("chip")
        clear_btn.clicked.connect(self.clear)

        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setMaximumBlockCount(MAX_EVENTS)

        header = QHBoxLayout()
        header.setContentsMargins(4, 0, 4, 0)
        header.addWidget(title)
        header.addStretch()
        header.addWidget(self.pair_combo)
        header.addWidget(self.level_combo)
        header.addWidget(self.filter_edit)
        header.addWidget(clear_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(4)
        layout.addLayout(header)
        layout.addWidget(self.view)

    # ---------- input ----------

    def append(self, event: LogEvent) -> None:
        self._events.append(event)
        if self._matches(event):
            self.view.appendHtml(self._render(event))
            self._scroll_to_end()

    def log(self, message: str, *, pair: str = "", level: str = "info") -> None:
        """Convenience for application-level messages that belong to no pair."""
        self.append(LogEvent(
            when=datetime.now().timestamp(), pair=pair, level=level, message=message
        ))

    def clear(self) -> None:
        self._events.clear()
        self.view.clear()

    def set_pairs(self, names: list[str]) -> None:
        """Rebuild the pair dropdown, keeping the current selection if it survives."""
        current = self.pair_combo.currentText()
        self.pair_combo.blockSignals(True)
        self.pair_combo.clear()
        self.pair_combo.addItem(ALL_PAIRS)
        for name in names:
            self.pair_combo.addItem(name)
        index = self.pair_combo.findText(current)
        self.pair_combo.setCurrentIndex(index if index >= 0 else 0)
        self.pair_combo.blockSignals(False)
        self._rebuild()

    # ---------- filtering ----------

    def _matches(self, event: LogEvent) -> bool:
        pair = self.pair_combo.currentText()
        if pair != ALL_PAIRS and event.pair != pair:
            return False
        floor = _LEVELS[self.level_combo.currentIndex()][1]
        if LEVEL_RANK.get(event.level, 0) < floor:
            return False
        needle = self.filter_edit.text().strip().lower()
        if needle:
            return needle in event.message.lower() or needle in event.pair.lower()
        return True

    def _rebuild(self) -> None:
        self.view.clear()
        for event in self._events:
            if self._matches(event):
                self.view.appendHtml(self._render(event))
        self._scroll_to_end()

    # ---------- rendering ----------

    @staticmethod
    def _pair_color(pair: str) -> str:
        # sum of code points, not hash(): PYTHONHASHSEED randomises str hashes
        # per process, which would repaint every pair on each launch
        return _PAIR_COLORS[sum(pair.encode("utf-8")) % len(_PAIR_COLORS)]

    def _render(self, event: LogEvent) -> str:
        stamp = datetime.fromtimestamp(event.when).strftime("%H:%M:%S")
        parts = [f'<span style="color:{_TIME_COLOR};">[{stamp}]</span>']
        if event.pair:
            parts.append(
                f'<span style="color:{self._pair_color(event.pair)};">'
                f'{escape(event.pair)}</span>'
            )
        color = (_COMMAND_COLOR if event.message.startswith("$")
                 else _LEVEL_COLORS.get(event.level, _LEVEL_COLORS["info"]))
        parts.append(f'<span style="color:{color};">{escape(event.message)}</span>')
        return " ".join(parts)

    def _scroll_to_end(self) -> None:
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.maximum())
