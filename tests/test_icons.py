"""Generated SVG icon set."""

import xml.etree.ElementTree as ET

import pytest

from unisonmaster import icons


@pytest.fixture(autouse=True)
def icon_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(icons, "ICON_DIR", tmp_path / "icons")
    icons._CACHE.clear()
    yield tmp_path / "icons"
    icons._CACHE.clear()


def test_every_icon_source_carries_the_colour_placeholder():
    for name, source in icons.ICONS.items():
        assert "@C@" in source, f"{name} has no @C@ placeholder"


def test_every_icon_source_is_an_svg():
    for name, source in icons.ICONS.items():
        assert source.startswith("<svg"), f"{name} is not an svg"
        assert source.rstrip().endswith("</svg>"), f"{name} is unterminated"


def test_every_icon_source_is_well_formed_xml():
    for name, source in icons.ICONS.items():
        rendered = source.replace("@C@", icons.NEUTRAL)
        try:
            ET.fromstring(rendered)
        except ET.ParseError as e:
            pytest.fail(f"{name} is not well-formed XML: {e}")


def test_every_state_has_an_icon_and_a_colour():
    for state in ("idle", "connect", "running", "watching", "retry", "error"):
        assert state in icons.STATE_ICONS
        assert state in icons.STATE_COLORS
        assert icons.STATE_ICONS[state] in icons.ICONS


def test_all_card_action_icons_exist():
    for name in ("sync", "watch", "filter", "merge", "edit", "trash",
                 "folder", "server", "swap", "more"):
        assert name in icons.ICONS


def test_ensure_icons_writes_every_file(icon_dir):
    icons.ensure_icons()
    for name in icons.ICONS:
        assert (icon_dir / f"{name}-{icons.NEUTRAL.lstrip('#')}.svg").exists()


def test_written_svg_has_the_colour_substituted(icon_dir):
    icons.ensure_icons()
    text = (icon_dir / f"sync-{icons.NEUTRAL.lstrip('#')}.svg").read_text()
    assert "@C@" not in text
    assert icons.NEUTRAL in text


def test_icon_path_creates_a_colour_variant_on_demand(icon_dir):
    path = icons.icon_path("watch", "#2f9e44")
    assert path.endswith("watch-2f9e44.svg")
    assert "#2f9e44" in open(path).read()


def test_icon_path_repairs_a_corrupt_file(icon_dir):
    path = icons.icon_path("watch", "#2f9e44")
    with open(path, "w") as f:
        f.write("not an svg at all")
    icons.icon_path("watch", "#2f9e44")
    assert "#2f9e44" in open(path).read()
    assert "not an svg" not in open(path).read()


def test_icon_path_repairs_an_undecodable_file(icon_dir):
    path = icons.icon_path("watch", "#2f9e44")
    with open(path, "wb") as f:
        f.write(b"\xff\xfe\x00garbage\x80\x81")
    result = icons.icon_path("watch", "#2f9e44")
    assert result == path
    text = open(path, encoding="utf-8").read()
    assert text == icons.ICONS["watch"].replace("@C@", "#2f9e44")


def test_icon_path_survives_a_write_failure(icon_dir, monkeypatch):
    """ensure_icons() runs before the window exists (app.main()); a disk-full
    or IsADirectoryError writing the SVG must not crash startup — a missing
    icon just renders blank."""
    import pathlib

    def boom(self, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(pathlib.Path, "write_text", boom)
    path = icons.icon_path("sync", "#123456")
    assert path.endswith("sync-123456.svg")


def test_icon_path_survives_a_mkdir_failure(icon_dir, monkeypatch):
    """ensure_icons() runs before the window exists (app.main()); a full
    disk (ENOSPC), a read-only home (EROFS/EPERM), or a path component
    that's a file (NotADirectoryError) raised by ICON_DIR.mkdir() must not
    crash startup — same as a write failure, a missing icon just renders
    blank."""
    import pathlib

    def boom(self, *args, **kwargs):
        raise PermissionError("read-only fs")

    monkeypatch.setattr(pathlib.Path, "mkdir", boom)
    path = icons.icon_path("sync", "#123456")
    assert path.endswith("sync-123456.svg")


def test_icon_path_normalises_hash_and_case_to_one_file(icon_dir):
    p1 = icons.icon_path("sync", "#FF0000")
    p2 = icons.icon_path("sync", "ff0000")
    assert p1 == p2
    assert icons.icon("sync", "#FF0000") is icons.icon("sync", "ff0000")


def test_icon_is_cached_per_name_and_colour(qapp, icon_dir):
    first = icons.icon("sync")
    second = icons.icon("sync")
    assert first is second
    assert icons.icon("sync", "#ff0000") is not first


def test_icon_returns_a_usable_qicon(qapp, icon_dir):
    assert not icons.icon("sync").isNull()


def test_unknown_icon_name_raises(qapp, icon_dir):
    with pytest.raises(KeyError):
        icons.icon("no-such-icon")
