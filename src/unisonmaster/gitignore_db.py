"""Fetch github/gitignore templates and convert them to Unison ignore syntax."""

import json
import os
import time

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from .config import CONFIG_DIR

CACHE_DIR = CONFIG_DIR / "gitignore"
INDEX_FILE = CACHE_DIR / "index.json"
CACHE_TTL = 7 * 24 * 3600  # refresh the catalog weekly

INDEX_URL = "https://api.github.com/repos/github/gitignore/git/trees/HEAD?recursive=1"
RAW_URL = "https://raw.githubusercontent.com/github/gitignore/HEAD/{}.gitignore"


def convert(text: str) -> tuple[list[str], int, int]:
    """gitignore lines → Unison ignore patterns.

    Returns (patterns, skipped_negations, skipped_unsupported). Negations
    (!) have no -ignore equivalent; leftover ** globs (a/**/b) are not
    expressible as Name/Path either.
    """
    patterns: list[str] = []
    negations = unsupported = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("!"):
            negations += 1
            continue
        line = line.replace("\\#", "#").replace("\\!", "!")
        line = line.rstrip("/")            # dir-only: ignoring the dir is enough
        any_depth = line.startswith("**/")
        if any_depth:
            line = line[3:]
        # a leading or inner slash anchors the pattern to the replica root
        anchored = not any_depth and "/" in line
        if line.endswith("/**"):           # contents of a dir: ignore the dir
            line = line[:-3]
        line = line.lstrip("/")
        if not line:
            continue
        if "**" in line or (any_depth and "/" in line):
            unsupported += 1               # not expressible as Name/Path
            continue
        prefix = "Path" if anchored else "Name"
        pattern = f"{prefix} {line}"
        if pattern not in patterns:
            patterns.append(pattern)
    return patterns, negations, unsupported


class GitignoreDB(QObject):
    """Async access to the template catalog, with an offline cache."""

    index_ready = Signal(list)          # sorted template names
    index_error = Signal(str)
    template_ready = Signal(str, str)   # name, gitignore text
    template_error = Signal(str, str)   # name, message

    def __init__(self, parent=None):
        super().__init__(parent)
        self._nam = QNetworkAccessManager(self)

    # ---------- index ----------

    def fetch_index(self):
        cached, fresh = self._read_cache(INDEX_FILE)
        if cached is not None and fresh:
            names = self._parse_index(cached)
            if names is not None:
                self.index_ready.emit(names)
                return
            cached = None  # corrupt cache: treat as absent, refetch
        reply = self._get(INDEX_URL)
        reply.finished.connect(lambda: self._on_index(reply, cached))

    def _on_index(self, reply: QNetworkReply, cached: str | None):
        reply.deleteLater()
        if reply.error() == QNetworkReply.NetworkError.NoError:
            try:
                tree = json.loads(bytes(reply.readAll()).decode())["tree"]
                names = sorted(
                    e["path"].removesuffix(".gitignore")
                    for e in tree if e["path"].endswith(".gitignore")
                )
                self._write_cache(INDEX_FILE, json.dumps(names))
                self.index_ready.emit(names)
                return
            except (ValueError, KeyError, TypeError):
                pass  # malformed response: fall back to the cache
        names = self._parse_index(cached) if cached is not None else None
        if names is not None:  # stale cache beats no catalog
            self.index_ready.emit(names)
        else:
            self.index_error.emit(
                "Could not download the template catalog: " + reply.errorString()
            )

    @staticmethod
    def _parse_index(cached: str) -> list | None:
        """Parse a cached index payload; None if it's corrupt/unusable."""
        try:
            return json.loads(cached)
        except (ValueError, TypeError):
            return None

    # ---------- templates ----------

    def fetch_template(self, name: str):
        cache_file = CACHE_DIR / (name.replace("/", "__") + ".gitignore")
        cached, fresh = self._read_cache(cache_file)
        if cached is not None and fresh:
            self.template_ready.emit(name, cached)
            return
        reply = self._get(RAW_URL.format(name))
        reply.finished.connect(lambda: self._on_template(reply, name, cache_file, cached))

    def _on_template(self, reply: QNetworkReply, name: str, cache_file, cached: str | None):
        reply.deleteLater()
        if reply.error() == QNetworkReply.NetworkError.NoError:
            text = bytes(reply.readAll()).decode(errors="replace")
            self._write_cache(cache_file, text)
            self.template_ready.emit(name, text)
        elif cached is not None:
            self.template_ready.emit(name, cached)
        else:
            self.template_error.emit(
                name, f"Could not download '{name}': " + reply.errorString()
            )

    # ---------- helpers ----------

    def _get(self, url: str) -> QNetworkReply:
        request = QNetworkRequest(QUrl(url))
        request.setTransferTimeout(15_000)
        return self._nam.get(request)

    @staticmethod
    def _read_cache(path) -> tuple[str | None, bool]:
        """(content, is_fresh); (None, False) when the file is missing."""
        try:
            age = time.time() - path.stat().st_mtime
            return path.read_text(), age < CACHE_TTL
        except OSError:
            return None, False

    @staticmethod
    def _write_cache(path, content: str):
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            tmp_path = path.with_name(path.name + f".tmp{os.getpid()}")
            tmp_path.write_text(content)
            os.replace(tmp_path, path)
        except OSError:
            pass  # cache is best-effort
