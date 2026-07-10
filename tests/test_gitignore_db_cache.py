"""Corrupt on-disk cache must not crash GitignoreDB.fetch_index/_on_index."""

import json

import pytest

from unisonmaster import gitignore_db as gdb
from unisonmaster.gitignore_db import GitignoreDB


class _StubSignal:
    def __init__(self):
        self._slot = None

    def connect(self, slot):
        self._slot = slot


class _StubReply:
    """A QNetworkReply stand-in that is never actually fired."""

    def __init__(self):
        self.finished = _StubSignal()
        self.deleted = False

    def deleteLater(self):
        self.deleted = True


@pytest.fixture
def isolated_cache(tmp_path, monkeypatch):
    cache_dir = tmp_path / "gitignore"
    index_file = cache_dir / "index.json"
    monkeypatch.setattr(gdb, "CACHE_DIR", cache_dir)
    monkeypatch.setattr(gdb, "INDEX_FILE", index_file)
    return cache_dir, index_file


def test_fetch_index_with_corrupt_fresh_cache_does_not_raise(qapp, isolated_cache, monkeypatch):
    """A torn/corrupt-but-fresh cache must be treated as no cache: fall
    through to a network fetch instead of raising out of the Qt slot."""
    cache_dir, index_file = isolated_cache
    cache_dir.mkdir(parents=True)
    index_file.write_text("{not valid json")  # corrupt, but fresh (just written)

    calls = []

    def fake_get(self, url):
        calls.append(url)
        return _StubReply()

    monkeypatch.setattr(GitignoreDB, "_get", fake_get)

    db = GitignoreDB()
    emitted = []
    db.index_ready.connect(lambda names: emitted.append(names))

    db.fetch_index()  # must not raise

    # corrupt cache treated as absent: network fetch attempted, no bogus emit
    assert calls == [gdb.INDEX_URL]
    assert emitted == []


def test_on_index_with_corrupt_stale_cache_and_bad_response_does_not_raise(
    qapp, isolated_cache, monkeypatch
):
    """When the network response is also malformed, a corrupt cached
    fallback must not raise (also covers the TypeError case, e.g.
    {"tree": null})."""
    db = GitignoreDB()
    emitted = []
    errors = []
    db.index_ready.connect(lambda names: emitted.append(names))
    db.index_error.connect(lambda msg: errors.append(msg))

    class _BadReply:
        def deleteLater(self):
            pass

        def error(self):
            from PySide6.QtNetwork import QNetworkReply

            return QNetworkReply.NetworkError.NoError

        def readAll(self):
            return b'{"tree": null}'

        def errorString(self):
            return "no error"

    db._on_index(_BadReply(), "{not valid json")  # corrupt cached fallback

    # must not raise; with no usable cache or response, reports an error
    # instead of emitting a bogus/partial catalog
    assert emitted == []
    assert len(errors) == 1
