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
