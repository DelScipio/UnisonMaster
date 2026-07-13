"""Card status/activity label formatting."""

from datetime import datetime

from unisonmaster.status_text import format_last_sync, state_label, transfer_activity

NOW = datetime(2026, 7, 14, 15, 0, 0)


def test_last_sync_today_shows_time_only():
    epoch = datetime(2026, 7, 14, 14, 32).timestamp()
    assert format_last_sync(epoch, NOW) == "14:32"


def test_last_sync_other_day_shows_date_and_time():
    epoch = datetime(2026, 7, 13, 23, 5).timestamp()
    assert format_last_sync(epoch, NOW) == "2026-07-13 23:05"


def test_idle_without_last_sync():
    assert state_label("idle") == "Idle"


def test_idle_with_last_sync():
    epoch = datetime(2026, 7, 14, 14, 32).timestamp()
    assert state_label("idle", last_sync=epoch, now=NOW) == "Idle · synced 14:32"


def test_idle_with_corrupt_last_sync_falls_back():
    assert state_label("idle", last_sync="garbage") == "Idle"  # type: ignore[arg-type]


def test_connect():
    assert state_label("connect") == "Connecting…"


def test_running_without_percent():
    assert state_label("running") == "Syncing…"


def test_running_with_percent():
    assert state_label("running", pct=45) == "Syncing 45%"


def test_watching_instant():
    assert state_label("watching") == "Watching (instant)"


def test_watching_polling():
    assert state_label("watching", poll=True) == "Watching (polling every 30 s)"


def test_retry_with_delay():
    assert state_label("retry", retry_secs=10) == "Reconnecting in 10 s"


def test_retry_without_delay():
    assert state_label("retry") == "Reconnecting…"


def test_error():
    assert state_label("error") == "Failed — see log"


def test_transfer_activity_combines_file_speed_eta():
    detail = "0/1 (139 MiB of 2.38 GiB) 2.4 MiB/s 00:13:30 ETA"
    assert (transfer_activity("Copying img_1909.jpg", detail)
            == "Copying img_1909.jpg · 2.4 MiB/s · ETA 00:13:30")


def test_transfer_activity_without_file():
    detail = "0/1 (139 MiB of 2.38 GiB) 2.4 MiB/s 00:13:30 ETA"
    assert transfer_activity(None, detail) == "2.4 MiB/s · ETA 00:13:30"


def test_transfer_activity_unparseable_detail_passed_through():
    assert transfer_activity(None, "something odd") == "something odd"
