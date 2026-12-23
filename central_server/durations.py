"""Power durations derived only from stored OS power events."""

from __future__ import annotations

from datetime import datetime
import heapq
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

    candidates: list[dict[str, Any]] = []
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
                candidates.append({"start": bounded[0], "end": bounded[1], "kind": "on",
                                   "start_event_id": startup["event_id"], "end_event_id": shutdown["event_id"],
                                   "ongoing": False})
                event_durations.setdefault(shutdown["event_id"], []).append({"kind": "on", "seconds": int((bounded[1] - bounded[0]).total_seconds()), "ongoing": False})
            continue

        unexpected = next((item for item in unexpected_by_session.get(session, []) if parse_utc(item["event_timestamp"]) >= start_time), None)
        if unexpected is not None:
            stop_time = parse_utc(unexpected["metadata"]["last_known_active_at"])
            bounded = _clamp_interval(start_time, stop_time, onboarded, end_time)
            if bounded:
                candidates.append({"start": bounded[0], "end": bounded[1], "kind": "on",
                                   "start_event_id": startup["event_id"], "end_event_id": unexpected["event_id"],
                                   "ongoing": False})
                event_durations.setdefault(unexpected["event_id"], []).append({"kind": "on", "seconds": int((bounded[1] - bounded[0]).total_seconds()), "ongoing": False})
            continue

        if current_status == "ONLINE" and current_session_id == session:
            bounded = _clamp_interval(start_time, end_time, onboarded, end_time)
            if bounded:
                candidates.append({"start": bounded[0], "end": bounded[1], "kind": "on",
                                   "start_event_id": startup["event_id"], "end_event_id": None,
                                   "ongoing": True})
                event_durations.setdefault(startup["event_id"], []).append({"kind": "on", "seconds": int((bounded[1] - bounded[0]).total_seconds()), "ongoing": True})
                ongoing_session = session

    # A regular OS shutdown notification and a later startup bound a known OFF
    # interval. Unexpected recovery observations are deliberately excluded.
    available_shutdowns: dict[str, list[dict[str, Any]]] = {}
    latest_shutdowns: list[tuple[int, str, str]] = []
    for startup in ordered:
        if startup["event_type"] == "shutdown":
            session = startup["power_session_id"]
            available_shutdowns.setdefault(session, []).append(startup)
            heapq.heappush(latest_shutdowns, (-int(parse_utc(startup["event_timestamp"]).timestamp()),
                                               session, startup["event_id"]))
            continue
        if startup["event_type"] != "startup":
            continue
        start_time = parse_utc(startup["event_timestamp"])
        skipped: list[tuple[int, str, str]] = []
        previous = None
        while latest_shutdowns:
            candidate = heapq.heappop(latest_shutdowns)
            _, session, event_id = candidate
            stack = available_shutdowns.get(session, [])
            if not stack or stack[-1]["event_id"] != event_id:
                continue  # older same-session shutdown superseded in the heap
            if session == startup["power_session_id"]:
                skipped.append(candidate)
                continue
            previous = stack.pop()
            if stack:
                event = stack[-1]
                heapq.heappush(latest_shutdowns, (-int(parse_utc(event["event_timestamp"]).timestamp()),
                                                  session, event["event_id"]))
            break
        for candidate in skipped:
            heapq.heappush(latest_shutdowns, candidate)
        if previous is None:
            continue
        bounded = _clamp_interval(parse_utc(previous["event_timestamp"]), start_time, onboarded, end_time)
        if bounded:
            candidates.append({"start": bounded[0], "end": bounded[1], "kind": "off",
                               "start_event_id": previous["event_id"], "end_event_id": startup["event_id"],
                               "ongoing": False})
            event_durations.setdefault(startup["event_id"], []).append({"kind": "off", "seconds": int((bounded[1] - bounded[0]).total_seconds()), "ongoing": False})

    # Partition overlaps so malformed or contradictory event sequences cannot
    # double-count any clock time. Conflicting classifications remain unknown.
    starts_at: dict[datetime, list[int]] = {}
    ends_at: dict[datetime, list[int]] = {}
    for index, candidate in enumerate(candidates):
        starts_at.setdefault(candidate["start"], []).append(index)
        ends_at.setdefault(candidate["end"], []).append(index)
    boundaries = sorted(set(starts_at) | set(ends_at))
    on_seconds = off_seconds = 0
    candidate_seconds = [0] * len(candidates)
    active: set[int] = set()
    for left, right in zip(boundaries, boundaries[1:]):
        active.difference_update(ends_at.get(left, ()))
        active.update(starts_at.get(left, ()))
        kinds = {candidates[index]["kind"] for index in active}
        seconds = max(0, int((right - left).total_seconds()))
        if kinds == {"on"}:
            on_seconds += seconds
            if len(active) == 1:
                candidate_seconds[next(iter(active))] += seconds
        elif kinds == {"off"}:
            off_seconds += seconds
            if len(active) == 1:
                candidate_seconds[next(iter(active))] += seconds

    intervals = []
    interval_pairs: dict[str, dict[str, Any]] = {}
    for index, candidate in enumerate(candidates):
        total = int((candidate["end"] - candidate["start"]).total_seconds())
        if total <= 0 or candidate_seconds[index] != total:
            continue
        item = {"kind": candidate["kind"], "seconds": total, "ongoing": candidate["ongoing"],
                "start_event_id": candidate["start_event_id"], "end_event_id": candidate["end_event_id"]}
        intervals.append(item)
        if item["end_event_id"]:
            interval_pairs[f"{item['end_event_id']}:{item['start_event_id']}"] = item

    # The view lists newest first. Any event-to-event time not represented by
    # one fully classified matched interval is explicitly labelled unknown.
    timeline_gaps: dict[str, int] = {}
    for older, newer in zip(ordered, ordered[1:]):
        older_at, newer_at = parse_utc(older["event_timestamp"]), parse_utc(newer["event_timestamp"])
        gap_start = max(older_at, onboarded)
        seconds = max(0, int((newer_at - gap_start).total_seconds()))
        pair = f"{newer['event_id']}:{older['event_id']}"
        if seconds and pair not in interval_pairs:
            timeline_gaps[pair] = seconds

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
        "intervals": intervals,
        "timeline_intervals": interval_pairs,
        "timeline_gaps": timeline_gaps,
    }


def format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    days, remainder = divmod(seconds, 86_400)
    hours, remainder = divmod(remainder, 3_600)
    minutes, secs = divmod(remainder, 60)
    return f"{days}d {hours:02d}h {minutes:02d}m {secs:02d}s" if days else f"{hours:02d}h {minutes:02d}m {secs:02d}s"
