"""Versioned historical power event schema."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4
import json
import re

TYPES = {"startup", "shutdown", "unexpected_shutdown"}
SOURCES = {"agent_clock", "os_boot_time", "os_shutdown_notification", "recovery_observation"}
SYSTEMS = {"linux", "windows", "macos"}
REQUIRED = {"schema_version", "event_id", "device_id", "laboratory_id", "system_hostname", "operating_system", "power_session_id", "event_type", "event_timestamp", "timestamp_source"}
ALLOWED = REQUIRED | {"display_name", "metadata"}
LAB_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def utc_string(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("timezone required")
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_utc(value: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError("UTC timestamp ending in Z required")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        raise ValueError("UTC timestamp required")
    return parsed


def validate_event(event: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(event, dict) or REQUIRED - event.keys() or event.keys() - ALLOWED:
        raise ValueError("invalid event fields")
    if type(event["schema_version"]) is not int or event["schema_version"] != 1:
        raise ValueError("unsupported event schema")
    for key in ("event_id", "device_id"):
        UUID(event[key])
    for key in ("laboratory_id", "system_hostname", "power_session_id"):
        if not isinstance(event[key], str) or not event[key] or len(event[key]) > 255:
            raise ValueError(f"invalid {key}")
    if not LAB_ID.fullmatch(event["laboratory_id"]):
        raise ValueError("invalid laboratory ID")
    if event["operating_system"] not in SYSTEMS or event["event_type"] not in TYPES:
        raise ValueError("invalid operating system or event type")
    if event["timestamp_source"] not in SOURCES:
        raise ValueError("invalid timestamp source")
    parse_utc(event["event_timestamp"])
    if "display_name" in event and event["display_name"] is not None and (not isinstance(event["display_name"], str) or len(event["display_name"]) > 255):
        raise ValueError("invalid display name")
    metadata = event.get("metadata", {})
    if not isinstance(metadata, dict):
        raise ValueError("invalid metadata")
    if len(json.dumps(metadata).encode("utf-8")) > 32_768:
        raise ValueError("metadata too large")
    if event["event_type"] == "unexpected_shutdown":
        if metadata.get("exact_shutdown_at", "missing") is not None or "last_known_active_at" not in metadata:
            raise ValueError("unexpected shutdown needs last known active and unknown exact time")
        parse_utc(metadata["last_known_active_at"])
        if event["timestamp_source"] != "recovery_observation":
            raise ValueError("invalid recovery timestamp source")
    if event["event_type"] == "shutdown" and event["timestamp_source"] != "os_shutdown_notification":
        raise ValueError("shutdown requires OS notification")
    return event


def new_event(*, device_id: str, laboratory_id: str, system_hostname: str, display_name: str | None, operating_system: str, power_session_id: str, event_type: str, event_timestamp: str, timestamp_source: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    event: dict[str, Any] = {"schema_version": 1, "event_id": str(uuid4()), "device_id": device_id, "laboratory_id": laboratory_id, "system_hostname": system_hostname, "operating_system": operating_system, "power_session_id": power_session_id, "event_type": event_type, "event_timestamp": event_timestamp, "timestamp_source": timestamp_source}
    if display_name:
        event["display_name"] = display_name
    if metadata is not None:
        event["metadata"] = metadata
    return validate_event(event)
