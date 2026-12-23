"""Durable, single-process node repository and availability model."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from pathlib import Path
from typing import Any, Callable
from uuid import UUID

from agent.storage.files import append_jsonl, atomic_json, ensure_directory, read_json, read_jsonl
from shared.events import LAB_ID, parse_utc, utc_now, validate_event


def valid_id(device_id: str) -> str:
    try:
        return str(UUID(device_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("invalid device ID") from exc


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class NodeStore:
    def __init__(self, directory: Path, *, monotonic: Callable[[], float] = time.monotonic):
        self.directory = directory
        self.monotonic = monotonic
        self.lock = threading.RLock()
        self.config = read_json(directory / "config.json")
        if not isinstance(self.config, dict) or self.config.get("schema_version") != 1 or not isinstance(self.config.get("laboratory_id"), str) or not LAB_ID.fullmatch(self.config["laboratory_id"]):
            raise ValueError("invalid node configuration")
        self.lab_id = self.config["laboratory_id"]
        self.threshold = self.config.get("unreachable_threshold_seconds", 90)
        if type(self.threshold) is not int or not 1 <= self.threshold <= 3600:
            raise ValueError("invalid unreachable threshold")
        self.credentials = read_json(directory / "credentials.json")
        if not isinstance(self.credentials, dict) or not isinstance(self.credentials.get("admin_hash"), str) or not isinstance(self.credentials.get("devices"), dict):
            raise ValueError("invalid node credentials")
        self.devices: dict[str, dict[str, Any]] = {}
        self.events: dict[str, list[dict[str, Any]]] = {}
        self.event_ids: dict[str, dict[str, str]] = {}
        self.heartbeats: dict[str, dict[str, Any]] = {}
        self.ever_heartbeat: set[str] = set()
        self._load()

    def _device_dir(self, device_id: str) -> Path:
        return self.directory / "devices" / valid_id(device_id)

    def _load(self) -> None:
        for device_id in self.credentials["devices"]:
            valid_id(device_id)
            device_dir = self._device_dir(device_id)
            metadata = read_json(device_dir / "device.json", {"schema_version": 1, "device_id": device_id, "laboratory_id": self.lab_id, "system_hostname": None, "display_name": None, "operating_system": None, "last_heartbeat_received_at": None})
            if not isinstance(metadata, dict) or metadata.get("device_id") != device_id or metadata.get("laboratory_id") != self.lab_id:
                raise ValueError("invalid device metadata")
            self.devices[device_id] = metadata
            if metadata.get("last_heartbeat_received_at"):
                self.ever_heartbeat.add(device_id)
            records: list[dict[str, Any]] = []
            for path in sorted((device_dir / "events").glob("*.jsonl")):
                for event in read_jsonl(path, repair_tail=True):
                    validate_event(event)
                    if event["device_id"] != device_id or event["laboratory_id"] != self.lab_id:
                        raise ValueError("event storage identity mismatch")
                    records.append(event)
            self.events[device_id] = records
            self.event_ids[device_id] = {event["event_id"]: json.dumps(event, sort_keys=True) for event in records}
            if records:
                last = max(records, key=lambda event: (parse_utc(event["event_timestamp"]), event["event_id"]))
                metadata.update(system_hostname=last["system_hostname"], display_name=last.get("display_name"), operating_system=last["operating_system"])
                metadata["last_event_timestamp"] = last["event_timestamp"]
                atomic_json(device_dir / "device.json", metadata)

    def authenticate(self, device_id: str, token: str) -> bool:
        digest = self.credentials["devices"].get(device_id)
        return isinstance(digest, str) and hmac.compare_digest(digest, token_hash(token))

    def authenticate_admin(self, token: str) -> bool:
        return hmac.compare_digest(self.credentials["admin_hash"], token_hash(token))

    def set_central_url(self, url: str) -> None:
        """Durably update only the node's central ingress origin."""
        with self.lock:
            updated = {**self.config, "central_url": url.rstrip("/")}
            atomic_json(self.directory / "config.json", updated)
            self.config = updated

    def _update_device(self, device_id: str, source: dict[str, Any], *, heartbeat_at: str | None = None) -> None:
        metadata = dict(self.devices[device_id])
        event_time = source.get("event_timestamp")
        previous = metadata.get("last_event_timestamp")
        if heartbeat_at is not None or not previous or (event_time and parse_utc(event_time) >= parse_utc(previous)):
            metadata.update(system_hostname=source["system_hostname"], display_name=source.get("display_name"), operating_system=source["operating_system"])
        if event_time and (not previous or parse_utc(event_time) >= parse_utc(previous)):
            metadata["last_event_timestamp"] = event_time
        if heartbeat_at is not None:
            metadata["last_heartbeat_received_at"] = heartbeat_at
        atomic_json(self._device_dir(device_id) / "device.json", metadata)
        self.devices[device_id] = metadata

    def ingest_events(self, device_id: str, events: list[dict[str, Any]]) -> dict[str, Any]:
        with self.lock:
            acknowledged: list[str] = []
            rejected: list[dict[str, str]] = []
            for event in events:
                event_id = event.get("event_id") if isinstance(event, dict) else None
                try:
                    validated = validate_event(event)
                    if validated["device_id"] != device_id or validated["laboratory_id"] != self.lab_id:
                        raise ValueError("identity mismatch")
                    fingerprint = json.dumps(validated, sort_keys=True)
                    previous = self.event_ids[device_id].get(validated["event_id"])
                    if previous is not None:
                        if previous != fingerprint:
                            raise ValueError("conflicting event ID")
                        self._update_device(device_id, validated)
                        acknowledged.append(validated["event_id"])
                        continue
                    month = parse_utc(validated["event_timestamp"]).strftime("%Y-%m")
                    append_jsonl(self._device_dir(device_id) / "events" / f"{month}.jsonl", validated)
                    self.event_ids[device_id][validated["event_id"]] = fingerprint
                    self.events[device_id].append(validated)
                    self._update_device(device_id, validated)
                    acknowledged.append(validated["event_id"])
                except (ValueError, TypeError, KeyError, AttributeError) as exc:
                    rejected.append({"event_id": event_id if isinstance(event_id, str) else "", "code": str(exc)})
            return {"schema_version": 1, "acknowledged_event_ids": acknowledged, "rejected": rejected}

    def heartbeat(self, device_id: str, body: dict[str, Any]) -> str:
        with self.lock:
            received_at = utc_now()
            self._update_device(device_id, body, heartbeat_at=received_at)
            self.heartbeats[device_id] = {"power_session_id": body["power_session_id"], "received_at": received_at, "monotonic": self.monotonic()}
            self.ever_heartbeat.add(device_id)
            return received_at

    def _latest_session(self, device_id: str) -> tuple[str | None, bool]:
        records = self.events[device_id]
        startups = [event for event in records if event["event_type"] == "startup"]
        if not startups:
            return None, False
        latest = max(startups, key=lambda event: (parse_utc(event["event_timestamp"]), event["event_id"]))
        session = latest["power_session_id"]
        shutdown = any(event["event_type"] == "shutdown" and event["power_session_id"] == session for event in records)
        return session, shutdown

    def device(self, device_id: str) -> dict[str, Any]:
        with self.lock:
            metadata = dict(self.devices[device_id])
            heartbeat = self.heartbeats.get(device_id)
            latest_session, shutdown = self._latest_session(device_id)
            if heartbeat and self.monotonic() - heartbeat["monotonic"] <= self.threshold:
                status = "ONLINE"
            elif shutdown and (not heartbeat or heartbeat["power_session_id"] == latest_session):
                status = "SHUTDOWN"
            elif heartbeat:
                status = "UNREACHABLE"
            elif self.events[device_id] or device_id in self.ever_heartbeat:
                status = "UNKNOWN"
            else:
                status = "NEVER SEEN"
            metadata["status"] = status
            metadata["event_count"] = len(self.events[device_id])
            metadata["power_session_id"] = heartbeat["power_session_id"] if heartbeat else latest_session
            metadata["last_heartbeat_age_seconds"] = max(0, self.monotonic() - heartbeat["monotonic"]) if heartbeat else None
            return metadata

    def all_devices(self) -> list[dict[str, Any]]:
        return [self.device(device_id) for device_id in sorted(self.devices)]

    def device_events(self, device_id: str) -> list[dict[str, Any]]:
        with self.lock:
            return list(self.events[device_id])

    def all_events(self) -> list[dict[str, Any]]:
        with self.lock:
            return [event for device_id in sorted(self.events) for event in self.events[device_id]]
