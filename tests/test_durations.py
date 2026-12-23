from __future__ import annotations

from uuid import uuid4

import pytest

from central_server.durations import format_duration, power_durations
from shared.events import new_event


def ev(kind: str, stamp: str, session: str, *, metadata=None):
    source = {"startup": "os_boot_time", "shutdown": "os_shutdown_notification", "unexpected_shutdown": "recovery_observation"}[kind]
    return new_event(device_id="99b5e2e4-f810-4c3b-92f4-79c19fbc9df2", laboratory_id="rit-virtusa",
                     system_hostname="rit-pc", display_name=None, operating_system="linux",
                     power_session_id=session, event_type=kind, event_timestamp=stamp,
                     timestamp_source=source, metadata=metadata)


def calculate(events, *, onboarded="2026-01-01T00:00:00Z", now="2026-01-01T10:00:00Z", status="UNKNOWN", session=None):
    return power_durations(events, onboarded_at=onboarded, now=now, current_status=status, current_session_id=session)


def test_duplicate_events_do_not_double_count():
    start = ev("startup", "2026-01-01T01:00:00Z", "boot-a")
    stop = ev("shutdown", "2026-01-01T03:00:00Z", "boot-a")
    result = calculate([start, start.copy(), stop, stop.copy()], now="2026-01-01T04:00:00Z")
    assert result["on_seconds"] == 7200
    assert result["off_seconds"] == 0
    assert result["unknown_seconds"] == 7200


def test_conflicting_copies_of_one_event_id_are_left_unknown():
    start = ev("startup", "2026-01-01T01:00:00Z", "boot-a")
    conflicting = dict(start, event_timestamp="2026-01-01T02:00:00Z")
    stop = ev("shutdown", "2026-01-01T03:00:00Z", "boot-a")
    result = calculate([start, conflicting, stop], now="2026-01-01T04:00:00Z")
    assert result["on_seconds"] == 0
    assert result["off_seconds"] == 0
    assert result["unknown_seconds"] == 14_400


def test_missing_shutdown_is_unknown_and_never_creates_off_time():
    start = ev("startup", "2026-01-01T01:00:00Z", "boot-a")
    result = calculate([start], now="2026-01-01T04:00:00Z", status="UNREACHABLE")
    assert result["on_seconds"] == 0
    assert result["off_seconds"] == 0
    assert result["unknown_seconds"] == 14_400


def test_online_current_session_is_reported_as_ongoing():
    start = ev("startup", "2026-01-01T01:00:00Z", "boot-a")
    result = calculate([start], now="2026-01-01T04:00:00Z", status="ONLINE", session="boot-a")
    assert result["on_seconds"] == 10_800
    assert result["ongoing_session_id"] == "boot-a"
    assert result["event_durations"][start["event_id"]][0]["ongoing"] is True


def test_events_from_before_onboarding_are_not_counted():
    start = ev("startup", "2026-01-01T01:00:00Z", "boot-a")
    stop = ev("shutdown", "2026-01-01T02:00:00Z", "boot-a")
    result = calculate([start, stop], onboarded="2026-01-01T03:00:00Z", now="2026-01-01T04:00:00Z")
    assert result["on_seconds"] == result["off_seconds"] == 0
    assert result["unknown_seconds"] == 3600


def test_pre_onboarding_boot_is_clamped_and_sessions_pair_by_id():
    old_start = ev("startup", "2026-01-01T01:00:00Z", "boot-a")
    old_stop = ev("shutdown", "2026-01-01T03:00:00Z", "boot-a")
    new_start = ev("startup", "2026-01-01T04:00:00Z", "boot-b")
    result = calculate([new_start, old_stop, old_start], onboarded="2026-01-01T02:30:00Z",
                       now="2026-01-01T05:00:00Z", status="ONLINE", session="boot-b")
    assert result["on_seconds"] == 5400
    assert result["off_seconds"] == 3600
    assert result["unknown_seconds"] == 0
    assert result["onboarded_at"] == "2026-01-01T02:30:00Z"


def test_delayed_offline_batch_is_sorted_and_unexpected_gap_is_unknown():
    start_a = ev("startup", "2026-01-01T01:00:00Z", "boot-a")
    stop_a = ev("shutdown", "2026-01-01T03:00:00Z", "boot-a")
    start_b = ev("startup", "2026-01-01T05:00:00Z", "boot-b")
    stop_b = ev("shutdown", "2026-01-01T07:00:00Z", "boot-b")
    start_c = ev("startup", "2026-01-01T08:00:00Z", "boot-c")
    result = calculate([start_c, stop_b, start_b, stop_a, start_a], now="2026-01-01T10:00:00Z", status="ONLINE", session="boot-c")
    assert result["on_seconds"] == 6 * 3600
    assert result["off_seconds"] == 3 * 3600
    assert result["unknown_seconds"] == 1 * 3600

    start = ev("startup", "2026-01-01T01:00:00Z", "boot-u")
    unexpected = ev("unexpected_shutdown", "2026-01-01T05:00:00Z", "boot-u",
                    metadata={"last_known_active_at": "2026-01-01T03:00:00Z", "exact_shutdown_at": None})
    recovered = calculate([unexpected, start], now="2026-01-01T06:00:00Z")
    assert recovered["on_seconds"] == 7200
    assert recovered["off_seconds"] == 0
    assert recovered["unknown_seconds"] == 4 * 3600


@pytest.mark.parametrize(("seconds", "expected"), [
    (0, "00h 00m 00s"), (3661, "01h 01m 01s"),
    (32557, "09h 02m 37s"), (90061, "1d 01h 01m 01s"),
    (8_384_049, "97d 00h 54m 09s"),
])
def test_duration_display(seconds, expected):
    assert format_duration(seconds) == expected


def test_timeline_intervals_keep_event_pairing_and_unknown_gaps_separate():
    start = ev("startup", "2026-01-01T20:25:45Z", "boot-b")
    shutdown = ev("shutdown", "2026-01-01T23:00:08Z", "boot-b")
    prior_shutdown = ev("shutdown", "2026-01-01T15:12:20Z", "boot-a")
    result = calculate([start, shutdown, prior_shutdown], onboarded="2026-01-01T00:00:00Z",
                       now="2026-01-02T00:00:00Z")
    on = next(item for item in result["intervals"] if item["kind"] == "on")
    off = next(item for item in result["intervals"] if item["kind"] == "off")
    assert (on["start_event_id"], on["end_event_id"], on["seconds"]) == (start["event_id"], shutdown["event_id"], 9263)
    assert (off["start_event_id"], off["end_event_id"], off["seconds"]) == (prior_shutdown["event_id"], start["event_id"], 18805)
    assert result["timeline_intervals"][f"{shutdown['event_id']}:{start['event_id']}"]["kind"] == "on"
    assert result["timeline_intervals"][f"{start['event_id']}:{prior_shutdown['event_id']}"]["kind"] == "off"
    assert result["timeline_gaps"] == {}
