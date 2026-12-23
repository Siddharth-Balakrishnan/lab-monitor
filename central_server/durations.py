"""Power durations derived only from stored OS power events."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from shared.events import parse_utc


def _clamp_interval(start: datetime, end: datetime, onboarded: datetime, now: datetime) -> tuple[datetime, datetime] | None:
    left = max(start, onboarded)
    right = min(end, now)
    return (left, right) if right > left else None


def power_durations(
    events: list[dict[str, Any]],
    *,
    onboarded_at: str,
    now: str,
    current_status: str,
    current_session_id: str | None,
) -> dict[str, Any]:
    """Return known ON/OFF totals and leave every other interval unknown.

    Event IDs are deduplicated before pairing. Startup/shutdown pairing is by
    power session; a confirmed shutdown can define OFF time until the next
    startup. An unexpected shutdown caps known ON time at last-known-active
    and never supplies an exact OFF boundary.
    """
    onboarded = parse_utc(onboarded_at)
    end_time = parse_utc(now)
    if end_time < onboarded:
        end_time = onboarded

    unique: dict[str, dict[str, Any]] = {}
    conflicting_ids: set[str] = set()
    for event in events:
        if event.get("event_type") not in {"startup", "shutdown", "unexpected_shutdown"}:
            continue
        event_id = event["event_id"]
        if event_id in conflicting_ids:
            continue
        previous = unique.get(event_id)
        if previous is not None and previous != event:
            unique.pop(event_id, None)
            conflicting_ids.add(event_id)
        else:
            unique[event_id] = event
    ordered = sorted(unique.values(), key=lambda item: (parse_utc(item["event_timestamp"]), item["event_id"]))
    starts_by_session: dict[str, list[dict[str, Any]]] = {}
    shutdowns_by_session: dict[str, list[dict[str, Any]]] = {}
    unexpected_by_session: dict[str, list[dict[str, Any]]] = {}
    for event in ordered:
        session = event["power_session_id"]
        if event["event_type"] == "startup":
            starts_by_session.setdefault(session, []).append(event)
        elif event["event_type"] == "shutdown":
            shutdowns_by_session.setdefault(session, []).append(event)
        else:
            unexpected_by_session.setdefault(session, []).append(event)

    candidates: list[tuple[datetime, datetime, str, str]] = []
    event_durations: dict[str, list[dict[str, Any]]] = {}
    ongoing_session: str | None = None
    for session, starts in starts_by_session.items():
        startup = starts[0]
        start_time = parse_utc(startup["event_timestamp"])
        shutdown = next((item for item in shutdowns_by_session.get(session, []) if parse_utc(item["event_timestamp"]) >= start_time), None)
        if shutdown is not None:
            stop_time = parse_utc(shutdown["event_timestamp"])
            bounded = _clamp_interval(start_time, stop_time, onboarded, end_time)
            if bounded:
                candidates.append((*bounded, "on", shutdown["event_id"]))
                event_durations.setdefault(shutdown["event_id"], []).append({"kind": "on", "seconds": int((bounded[1] - bounded[0]).total_seconds()), "ongoing": False})
            continue

        unexpected = next((item for item in unexpected_by_session.get(session, []) if parse_utc(item["event_timestamp"]) >= start_time), None)
        if unexpected is not None:
            stop_time = parse_utc(unexpected["metadata"]["last_known_active_at"])
            bounded = _clamp_interval(start_time, stop_time, onboarded, end_time)
            if bounded:
                candidates.append((*bounded, "on", unexpected["event_id"]))
                event_durations.setdefault(unexpected["event_id"], []).append({"kind": "on", "seconds": int((bounded[1] - bounded[0]).total_seconds()), "ongoing": False})
            continue

        if current_status == "ONLINE" and current_session_id == session:
            bounded = _clamp_interval(start_time, end_time, onboarded, end_time)
            if bounded:
                candidates.append((*bounded, "on", startup["event_id"]))
                event_durations.setdefault(startup["event_id"], []).append({"kind": "on", "seconds": int((bounded[1] - bounded[0]).total_seconds()), "ongoing": True})
                ongoing_session = session

    # A regular OS shutdown notification and a later startup bound a known OFF
    # interval. Unexpected recovery observations are deliberately excluded.
    used_shutdowns: set[str] = set()
    for startup in ordered:
        if startup["event_type"] != "startup":
            continue
        start_time = parse_utc(startup["event_timestamp"])
        previous = next((item for item in reversed(ordered)
                         if item["event_type"] == "shutdown"
                         and item["power_session_id"] != startup["power_session_id"]
                         and item["event_id"] not in used_shutdowns
                         and parse_utc(item["event_timestamp"]) < start_time), None)
        if previous is None:
            continue
        used_shutdowns.add(previous["event_id"])
        bounded = _clamp_interval(parse_utc(previous["event_timestamp"]), start_time, onboarded, end_time)
        if bounded:
            candidates.append((*bounded, "off", startup["event_id"]))
            event_durations.setdefault(startup["event_id"], []).append({"kind": "off", "seconds": int((bounded[1] - bounded[0]).total_seconds()), "ongoing": False})

    # Partition overlaps so malformed or contradictory event sequences cannot
    # double-count any clock time. Conflicting classifications remain unknown.
    boundaries = sorted({point for left, right, _, _ in candidates for point in (left, right)})
    on_seconds = off_seconds = 0
    for left, right in zip(boundaries, boundaries[1:]):
        kinds = {kind for start, stop, kind, _ in candidates if start <= left and stop >= right}
        seconds = max(0, int((right - left).total_seconds()))
        if kinds == {"on"}:
            on_seconds += seconds
        elif kinds == {"off"}:
            off_seconds += seconds

    elapsed = max(0, int((end_time - onboarded).total_seconds()))
    unknown_seconds = max(0, elapsed - on_seconds - off_seconds)
    known = on_seconds + off_seconds
    return {
        "onboarded_at": onboarded_at,
        "on_seconds": on_seconds,
        "off_seconds": off_seconds,
        "unknown_seconds": unknown_seconds,
        "known_seconds": known,
        "on_percent": (100 * on_seconds / known) if known else 0.0,
        "off_percent": (100 * off_seconds / known) if known else 0.0,
        "ongoing_session_id": ongoing_session,
        "event_durations": event_durations,
    }


def format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    days, remainder = divmod(seconds, 86_400)
    hours, remainder = divmod(remainder, 3_600)
    minutes, secs = divmod(remainder, 60)
    return f"{days}d {hours:02d}:{minutes:02d}:{secs:02d}" if days else f"{hours:02d}:{minutes:02d}:{secs:02d}"
