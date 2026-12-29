"""Profile/settings persistence: round-trips, permissions, defaults."""

import json
import stat

import pytest

import unisonmaster.config as config


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "profiles.json")
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(config, "_unusable", [])
    monkeypatch.setattr(config, "_known", {})
    return config


PROFILE = {
    "name": "Docs",
    "local": "/home/x/Docs",
    "user": "dev",
    "host": "example",
    "port": 2222,
    "remote": "/srv/docs",
    "ignores": ["Name *.tmp"],
}


def test_profiles_round_trip(cfg):
    cfg.save_profiles([PROFILE])
    assert cfg.load_profiles() == [PROFILE]


def test_profiles_file_is_private(cfg):
    cfg.save_profiles([PROFILE])
    mode = stat.S_IMODE(cfg.CONFIG_FILE.stat().st_mode)
    assert mode == 0o600  # may contain passwords


def test_load_profiles_missing_file_returns_empty(cfg):
    assert cfg.load_profiles() == []


def test_load_profiles_corrupt_json_returns_empty(cfg):
    cfg.CONFIG_FILE.write_text("{not json")
    assert cfg.load_profiles() == []


def test_settings_defaults_when_file_absent(cfg):
    assert cfg.load_settings() == cfg.DEFAULT_SETTINGS


def test_settings_partial_file_merged_over_defaults(cfg):
    cfg.SETTINGS_FILE.write_text(json.dumps({"ssh_compression": True}))
    loaded = cfg.load_settings()
    assert loaded["ssh_compression"] is True
    assert loaded["max_threads"] == cfg.DEFAULT_SETTINGS["max_threads"]


def test_settings_round_trip(cfg):
    settings = {**cfg.DEFAULT_SETTINGS, "max_threads": 5}
    cfg.save_settings(settings)
    assert cfg.load_settings() == settings


def test_settings_corrupt_json_falls_back_to_defaults(cfg):
    cfg.SETTINGS_FILE.write_text("][")
    assert cfg.load_settings() == cfg.DEFAULT_SETTINGS


def test_settings_unknown_keys_are_tolerated(cfg):
    # a file written by a newer version must not break loading
    cfg.SETTINGS_FILE.write_text(json.dumps({"future_option": 1}))
    loaded = cfg.load_settings()
    assert loaded["future_option"] == 1
    assert loaded["fast_ciphers"] is True


def test_load_profiles_rejects_non_list(cfg):
    cfg.CONFIG_FILE.write_text(json.dumps({"local": "/x"}))
    assert cfg.load_profiles() == []


def test_load_profiles_drops_non_dict_entries(cfg):
    cfg.CONFIG_FILE.write_text(json.dumps([PROFILE, "garbage", 42]))
    assert cfg.load_profiles() == [PROFILE]
    assert cfg.skipped_profiles() == 2


def test_load_profiles_drops_entries_missing_required_keys(cfg):
    cfg.CONFIG_FILE.write_text(json.dumps([PROFILE, {"name": "no roots"}]))
    assert cfg.load_profiles() == [PROFILE]
    assert cfg.skipped_profiles() == 1


def test_load_profiles_valid_round_trip_reports_zero_skips(cfg):
    cfg.save_profiles([PROFILE])
    assert cfg.load_profiles() == [PROFILE]
    assert cfg.skipped_profiles() == 0


def test_ensure_assets_writes_app_icon(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CHECK_SVG", tmp_path / "check.svg")
    monkeypatch.setattr(config, "APP_ICON_SVG", tmp_path / "app-icon.svg")
    config.ensure_assets()
    text = (tmp_path / "app-icon.svg").read_text()
    assert text.startswith("<svg")
    assert "</svg>" in text


def test_ensure_assets_second_run_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CHECK_SVG", tmp_path / "check.svg")
    monkeypatch.setattr(config, "APP_ICON_SVG", tmp_path / "app-icon.svg")
    config.ensure_assets()
    marks = {p: p.stat().st_mtime_ns for p in tmp_path.iterdir()}
    config.ensure_assets()
    assert {p: p.stat().st_mtime_ns for p in tmp_path.iterdir()} == marks


def test_ensure_assets_repairs_corrupt_file(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CHECK_SVG", tmp_path / "check.svg")
    monkeypatch.setattr(config, "APP_ICON_SVG", tmp_path / "app-icon.svg")
    config.ensure_assets()
    (tmp_path / "check.svg").write_text("truncated")
    config.ensure_assets()
    assert (tmp_path / "check.svg").read_text().startswith("<svg")


def test_save_profiles_leaves_no_temp_behind(cfg, tmp_path):
    cfg.save_profiles([PROFILE])
    assert list(tmp_path.glob("*.tmp*")) == []
    assert cfg.load_profiles() == [PROFILE]


def test_crashed_save_keeps_previous_profiles(cfg, monkeypatch):
    # a kill between write and replace must not truncate profiles.json:
    # the previous content stays loadable instead of degrading to []
    cfg.save_profiles([PROFILE])
    before = cfg.CONFIG_FILE.read_text()
    monkeypatch.setattr(cfg.os, "replace", lambda *_a, **_k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        cfg.save_profiles([])
    assert cfg.CONFIG_FILE.read_text() == before
    assert cfg.load_profiles() == [PROFILE]


def test_crashed_save_keeps_previous_settings(cfg, monkeypatch):
    cfg.save_settings({**cfg.DEFAULT_SETTINGS, "max_threads": 5})
    before = cfg.SETTINGS_FILE.read_text()
    monkeypatch.setattr(cfg.os, "replace", lambda *_a, **_k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        cfg.save_settings(cfg.DEFAULT_SETTINGS)
    assert cfg.SETTINGS_FILE.read_text() == before


# ---------- nothing is lost on save ----------


def test_unusable_entries_survive_the_next_save(cfg):
    odd = [{"name": "from the future"}, "garbage"]
    cfg.CONFIG_FILE.write_text(json.dumps([odd[0], PROFILE, odd[1]]))
    cfg.save_profiles(cfg.load_profiles())
    assert json.loads(cfg.CONFIG_FILE.read_text()) == [PROFILE, *odd]


@pytest.mark.parametrize("content", [b"[{ broken", b"\xff\xfe\x00bad", b'{"local": "/x"}'])
def test_damaged_profiles_are_kept_aside_when_saving(cfg, content):
    cfg.CONFIG_FILE.write_bytes(content)
    assert cfg.load_profiles() == []
    assert cfg.profiles_unreadable()
    assert cfg.CONFIG_FILE.read_bytes() == content  # loading changes nothing
    kept = cfg.save_profiles([PROFILE])
    assert kept.read_bytes() == content
    assert cfg.load_profiles() == [PROFILE]


def test_profiles_edited_while_running_are_kept_aside(cfg):
    cfg.save_profiles([PROFILE])
    edited = json.dumps([{**PROFILE, "name": "edited by hand"}])
    cfg.CONFIG_FILE.write_text(edited)
    assert cfg.save_profiles([PROFILE]).read_text() == edited


def test_ordinary_saves_keep_nothing_aside(cfg, tmp_path):
    cfg.save_profiles([PROFILE])
    cfg.load_profiles()
    assert cfg.save_profiles([]) is None
    assert cfg.save_profiles([PROFILE]) is None
    assert [p.name for p in tmp_path.iterdir()] == ["profiles.json"]


@pytest.mark.parametrize("change", [
    {"port": "abc"}, {"port": True}, {"port": 0}, {"local": 5}, {"host": ""},
    {"ignores": "Name x"}, {"ignores": [1]}, {"password": 7},
])
def test_wrongly_typed_profiles_are_skipped_not_fatal(cfg, change):
    cfg.CONFIG_FILE.write_text(json.dumps([{**PROFILE, **change}]))
    assert cfg.load_profiles() == []
    assert cfg.skipped_profiles() == 1


def test_harmless_quirks_are_normalised(cfg):
    cfg.CONFIG_FILE.write_text(json.dumps(
        [{**PROFILE, "port": "2222", "ignores": None, "password": None,
          "last_sync": "never", "future": 1}]))
    assert cfg.load_profiles() == [{**PROFILE, "ignores": [], "password": "", "future": 1}]


@pytest.mark.parametrize("content", [b"[1]", b"null", b"\xff"])
def test_settings_of_the_wrong_shape_fall_back_to_defaults(cfg, content):
    cfg.SETTINGS_FILE.write_bytes(content)
    assert cfg.load_settings() == cfg.DEFAULT_SETTINGS
    assert cfg.save_settings(cfg.DEFAULT_SETTINGS).read_bytes() == content


def test_settings_of_the_wrong_type_use_the_default(cfg):
    cfg.SETTINGS_FILE.write_text(json.dumps(
        {"max_threads": "many", "deletion_guard": None, "fast_ciphers": False}))
    assert cfg.load_settings() == {**cfg.DEFAULT_SETTINGS, "fast_ciphers": False}


def test_temp_file_is_never_readable_by_others(cfg, monkeypatch):
    modes = []
    real = cfg.os.replace

    def spy(src, dst):
        modes.append(stat.S_IMODE(src.stat().st_mode))
        real(src, dst)

    monkeypatch.setattr(cfg.os, "replace", spy)
    real_fsync = cfg.os.fsync
    monkeypatch.setattr(cfg.os, "fsync", lambda fd: (
        modes.append(stat.S_IMODE(cfg.os.fstat(fd).st_mode)), real_fsync(fd)))
    cfg.save_profiles([PROFILE])
    assert modes == [0o600, 0o600]


def test_symlinked_config_stays_a_symlink(cfg, tmp_path):
    target = tmp_path / "dotfiles.json"
    target.write_text("[]")
    cfg.CONFIG_FILE.symlink_to(target)
    cfg.load_profiles()
    cfg.save_profiles([PROFILE])
    assert cfg.CONFIG_FILE.is_symlink()
    assert json.loads(target.read_text()) == [PROFILE]


def test_failed_save_puts_a_damaged_file_back(tmp_path, monkeypatch):
    config.CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.CONFIG_FILE.write_text("[{ broken")
    config.load_profiles()

    def full(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(config, "_atomic_write_text", full)
    with pytest.raises(OSError):
        config.save_profiles([])
    assert config.CONFIG_FILE.read_text() == "[{ broken"
