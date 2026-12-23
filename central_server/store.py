"""Durable central history and live snapshot state for one process."""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable

from agent.storage.files import append_jsonl, atomic_json, read_json, read_jsonl
from heartbeat_node.store import valid_id
from shared.events import LAB_ID, parse_utc, utc_now, validate_event


def digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class CentralStore:
    def __init__(self, directory: Path, *, monotonic: Callable[[], float] = time.monotonic, now: Callable[[], str] = utc_now):
        self.directory = directory
        self.monotonic = monotonic
        self.now = now
        self.lock = threading.RLock()
        config = read_json(directory / "config.json")
        credentials = read_json(directory / "credentials.json")
        if not isinstance(config, dict) or config.get("schema_version") != 1 or not isinstance(credentials, dict) or credentials.get("schema_version") != 1 or not isinstance(credentials.get("nodes"), dict):
            raise ValueError("invalid central configuration")
        self.threshold = config.get("node_unreachable_threshold_seconds", 90)
        if type(self.threshold) is not int or not 1 <= self.threshold <= 3600:
            raise ValueError("invalid node threshold")
        self.credentials = credentials
        self.labs: dict[str, dict[str, Any]] = {}
        self.devices: dict[str, dict[str, dict[str, Any]]] = {}
        self.events: dict[str, dict[str, list[dict[str, Any]]]] = {}
        self.fingerprints: dict[str, dict[str, dict[str, str]]] = {}
        self.node_seen_mono: dict[str, float] = {}
        self.snapshot_complete: dict[str, bool] = {}
        self.parts: dict[str, dict[str, Any]] = {}
        self._load()

    def _lab_dir(self, lab_id: str) -> Path:
        if not LAB_ID.fullmatch(lab_id):
            raise ValueError("invalid laboratory ID")
        return self.directory / "laboratories" / lab_id

    def _device_dir(self, lab_id: str, device_id: str) -> Path:
        return self._lab_dir(lab_id) / "devices" / valid_id(device_id)

    def _load(self) -> None:
        for lab_id, entry in self.credentials["nodes"].items():
            lab_dir = self._lab_dir(lab_id)
            lab = read_json(lab_dir / "laboratory.json")
            if not isinstance(lab, dict) or lab.get("laboratory_id") != lab_id or lab.get("node_id") != entry.get("node_id"):
                raise ValueError("invalid laboratory metadata")
            self.labs[lab_id] = lab
            self.devices[lab_id] = {}
            self.events[lab_id] = {}
            self.fingerprints[lab_id] = {}
            self.snapshot_complete[lab_id] = False
            for device_dir in sorted((lab_dir / "devices").glob("*")):
                if not device_dir.is_dir():
                    continue
                device_id = valid_id(device_dir.name)
                metadata = read_json(device_dir / "device.json", {"schema_version": 1, "laboratory_id": lab_id, "device_id": device_id})
                if metadata.get("device_id") != device_id or metadata.get("laboratory_id") != lab_id:
                    raise ValueError("invalid central device metadata")
                records = []
                for path in sorted((device_dir / "events").glob("*.jsonl")):
                    for event in read_jsonl(path, repair_tail=True):
                        validate_event(event)
                        if event["laboratory_id"] != lab_id or event["device_id"] != device_id:
                            raise ValueError("central event identity mismatch")
                        records.append(event)
                if records:
                    latest = max(records, key=lambda event: (parse_utc(event["event_timestamp"]), event["event_id"]))
                    if not metadata.get("last_event_timestamp") or parse_utc(latest["event_timestamp"]) > parse_utc(metadata["last_event_timestamp"]):
                        metadata.update(system_hostname=latest["system_hostname"], display_name=latest.get("display_name"), operating_system=latest["operating_system"], last_event_timestamp=latest["event_timestamp"])
                        atomic_json(device_dir / "device.json", metadata)
                # Pre-duration repositories had no onboarding marker. Use the
                # earliest durable event as their known-history boundary; an
                # empty legacy registration starts at its first recovered view.
                if not metadata.get("onboarded_at"):
                    metadata["onboarded_at"] = min(records, key=lambda item: (parse_utc(item["event_timestamp"]), item["event_id"]))["event_timestamp"] if records else self.now()
                    metadata["onboarding_source"] = "legacy_first_event" if records else "legacy_first_observation"
                    atomic_json(device_dir / "device.json", metadata)
                self.devices[lab_id][device_id] = metadata
                self.events[lab_id][device_id] = records
                self.fingerprints[lab_id][device_id] = {event["event_id"]: json.dumps(event, sort_keys=True) for event in records}

    def authenticate_node(self, lab_id: str, node_id: str, token: str) -> bool:
        entry = self.credentials["nodes"].get(lab_id)
        return isinstance(entry, dict) and entry.get("node_id") == node_id and isinstance(entry.get("token_hash"), str) and hmac.compare_digest(entry["token_hash"], digest(token))

    def authenticate_admin(self, token: str) -> bool:
        stored = self.credentials.get("admin_hash")
        return isinstance(stored, str) and hmac.compare_digest(stored, digest(token))

    def _register_device(self, lab_id: str, device_id: str) -> None:
        valid_id(device_id)
        if any(device_id in devices for other, devices in self.devices.items() if other != lab_id):
            raise ValueError("device ID already belongs to another laboratory")
        if device_id not in self.devices[lab_id]:
            metadata = {"schema_version": 1, "laboratory_id": lab_id, "device_id": device_id, "system_hostname": None, "display_name": None, "operating_system": None, "last_known_status": "NEVER SEEN", "last_snapshot_generated_at": None, "last_heartbeat_received_at": None, "onboarded_at": self.now(), "onboarding_source": "central_first_observation"}
            atomic_json(self._device_dir(lab_id, device_id) / "device.json", metadata)
            self.devices[lab_id][device_id] = metadata
            self.events[lab_id][device_id] = []
            self.fingerprints[lab_id][device_id] = {}

    def _event_metadata(self, lab_id: str, device_id: str, event: dict[str, Any]) -> None:
        metadata = dict(self.devices[lab_id][device_id])
        previous = metadata.get("last_event_timestamp")
        if not previous or parse_utc(event["event_timestamp"]) >= parse_utc(previous):
            metadata.update(system_hostname=event["system_hostname"], display_name=event.get("display_name"), operating_system=event["operating_system"], last_event_timestamp=event["event_timestamp"])
            atomic_json(self._device_dir(lab_id, device_id) / "device.json", metadata)
            self.devices[lab_id][device_id] = metadata

    def ingest_events(self, lab_id: str, events: list[dict[str, Any]]) -> dict[str, Any]:
        with self.lock:
            acknowledged: list[str] = []
            rejected: list[dict[str, str]] = []
            for event in events:
                event_id = event.get("event_id") if isinstance(event, dict) else None
                try:
                    validate_event(event)
                    if event["laboratory_id"] != lab_id:
                        raise ValueError("event laboratory mismatch")
                    device_id = valid_id(event["device_id"])
                    self._register_device(lab_id, device_id)
                    fingerprint = json.dumps(event, sort_keys=True)
                    old = self.fingerprints[lab_id][device_id].get(event["event_id"])
                    if old is not None:
                        if old != fingerprint:
                            raise ValueError("conflicting event ID")
                        self._event_metadata(lab_id, device_id, event)
                        acknowledged.append(event["event_id"])
                        continue
                    month = parse_utc(event["event_timestamp"]).strftime("%Y-%m")
                    append_jsonl(self._device_dir(lab_id, device_id) / "events" / f"{month}.jsonl", event)
                    self.events[lab_id][device_id].append(event)
                    self.fingerprints[lab_id][device_id][event["event_id"]] = fingerprint
                    self._event_metadata(lab_id, device_id, event)
                    acknowledged.append(event["event_id"])
                except (ValueError, TypeError, KeyError, AttributeError) as exc:
                    rejected.append({"event_id": event_id if isinstance(event_id, str) else "", "code": str(exc)})
            return {"schema_version": 1, "acknowledged_event_ids": acknowledged, "rejected": rejected}

    def receive_part(self, lab_id: str, body: dict[str, Any]) -> str:
        with self.lock:
            generated = parse_utc(body["generated_at"])
            age = (parse_utc(self.now()) - generated).total_seconds()
            if age < -30 or age > self.threshold:
                raise ValueError("stale snapshot timestamp")
            snapshot_id = valid_id(body["snapshot_id"])
            previous = self.labs[lab_id].get("last_snapshot_generated_at")
            if previous and (generated < parse_utc(previous) or generated == parse_utc(previous) and snapshot_id != self.labs[lab_id].get("last_snapshot_id")):
                raise ValueError("snapshot older than accepted state")
            part_count = body["part_count"]
            part_index = body["part_index"]
            if type(part_count) is not int or type(part_index) is not int or not 1 <= part_count <= 100 or not 0 <= part_index < part_count:
                raise ValueError("invalid snapshot pagination")
            devices = body["devices"]
            if not isinstance(devices, list) or len(devices) > 50:
                raise ValueError("invalid snapshot devices")
            if len(devices) == 0 and part_count != 1:
                raise ValueError("empty snapshot part")
            for item in devices:
                if not isinstance(item, dict) or item.get("laboratory_id") != lab_id:
                    raise ValueError("invalid snapshot device")
                valid_id(item.get("device_id"))
                if item.get("status") not in {"ONLINE", "SHUTDOWN", "UNREACHABLE", "UNKNOWN", "NEVER SEEN"}:
                    raise ValueError("invalid device status")
                if item.get("last_heartbeat_received_at") is not None:
                    parse_utc(item["last_heartbeat_received_at"])
                if item.get("last_heartbeat_age_seconds") is not None and (not isinstance(item["last_heartbeat_age_seconds"], (int, float)) or not 0 <= item["last_heartbeat_age_seconds"] <= 86400):
                    raise ValueError("invalid heartbeat age")
            pending = self.parts.get(lab_id)
            if pending is None or pending["snapshot_id"] != snapshot_id:
                pending = {"snapshot_id": snapshot_id, "generated_at": body["generated_at"], "part_count": part_count, "items": {}}
                self.parts[lab_id] = pending
                self.snapshot_complete[lab_id] = False
            if pending["part_count"] != part_count or pending["generated_at"] != body["generated_at"]:
                raise ValueError("inconsistent snapshot parts")
            pending["items"][part_index] = devices
            received_at = self.now()
            self.node_seen_mono[lab_id] = self.monotonic()
            if len(pending["items"]) == part_count:
                all_devices = [item for index in range(part_count) for item in pending["items"][index]]
                ids = [item["device_id"] for item in all_devices]
                if len(ids) != len(set(ids)):
                    raise ValueError("duplicate device in snapshot")
                for item in all_devices:
                    device_id = item["device_id"]
                    self._register_device(lab_id, device_id)
                    metadata = dict(self.devices[lab_id][device_id])
                    metadata.update(system_hostname=item.get("system_hostname"), display_name=item.get("display_name"), operating_system=item.get("operating_system"), last_known_status=item["status"], last_snapshot_generated_at=body["generated_at"], last_snapshot_id=snapshot_id, last_heartbeat_received_at=item.get("last_heartbeat_received_at"), last_heartbeat_age_seconds=item.get("last_heartbeat_age_seconds"), power_session_id=item.get("power_session_id"))
                    atomic_json(self._device_dir(lab_id, device_id) / "device.json", metadata)
                    self.devices[lab_id][device_id] = metadata
                lab = dict(self.labs[lab_id])
                lab.update(last_node_heartbeat_at=received_at, last_snapshot_generated_at=body["generated_at"], last_snapshot_id=snapshot_id, software_version=body.get("software_version"))
                atomic_json(self._lab_dir(lab_id) / "laboratory.json", lab)
                self.labs[lab_id] = lab
                self.snapshot_complete[lab_id] = True
                del self.parts[lab_id]
            return received_at

    def node_online(self, lab_id: str) -> bool:
        seen = self.node_seen_mono.get(lab_id)
        return seen is not None and self.monotonic() - seen <= self.threshold

    def lab(self, lab_id: str) -> dict[str, Any]:
        with self.lock:
            result = dict(self.labs[lab_id])
            result["node_status"] = "ONLINE" if self.node_online(lab_id) else "UNREACHABLE"
            result["device_count"] = len(self.devices[lab_id])
            return result

    def device(self, lab_id: str, device_id: str) -> dict[str, Any]:
        with self.lock:
            result = dict(self.devices[lab_id][device_id])
            status = result.get("last_known_status", "UNKNOWN")
            if not self.node_online(lab_id) or not self.snapshot_complete[lab_id] or result.get("last_snapshot_id") != self.labs[lab_id].get("last_snapshot_id"):
                status = "UNKNOWN"
            elif status == "ONLINE":
                age = result.get("last_heartbeat_age_seconds")
                snapshot_at = result.get("last_snapshot_generated_at")
                if age is None or snapshot_at is None or age + max(0, (parse_utc(self.now()) - parse_utc(snapshot_at)).total_seconds()) > self.threshold:
                    status = "UNREACHABLE"
            result["status"] = status
            result["event_count"] = len(self.events[lab_id][device_id])
            return result

    def summary(self) -> dict[str, int]:
        with self.lock:
            devices = [self.device(lab, device) for lab in self.devices for device in self.devices[lab]]
            return {"laboratories": len(self.labs), "nodes_online": sum(self.node_online(lab) for lab in self.labs), "nodes_unreachable": sum(not self.node_online(lab) for lab in self.labs), "devices": len(devices), **{key.lower().replace(" ", "_"): sum(device["status"] == key for device in devices) for key in ("ONLINE", "SHUTDOWN", "UNREACHABLE", "UNKNOWN", "NEVER SEEN")}}

    def catalog_revision(self) -> str:
        """Stable change marker for browser views of lab/device membership."""
        with self.lock:
            catalog = "\n".join(f"{lab_id}/{device_id}" for lab_id in sorted(self.labs) for device_id in sorted(self.devices[lab_id]))
            return hashlib.sha256(catalog.encode("utf-8")).hexdigest()[:16]

    def query_events(self, *, lab_id: str | None = None, device_id: str | None = None, name: str | None = None, operating_system: str | None = None, event_type: str | None = None, from_at: str | None = None, to_at: str | None = None, power_session_id: str | None = None) -> list[dict[str, Any]]:
        with self.lock:
            start = parse_utc(from_at) if from_at else None
            end = parse_utc(to_at) if to_at else None
            records = []
            for lab, devices in self.events.items():
                if lab_id and lab != lab_id:
                    continue
                for device, events in devices.items():
                    if device_id and device != device_id:
                        continue
                    current = self.devices[lab][device]
                    for event in events:
                        stamp = parse_utc(event["event_timestamp"])
                        if start and stamp < start or end and stamp >= end:
                            continue
                        if operating_system and event["operating_system"] != operating_system or event_type and event["event_type"] != event_type or power_session_id and event["power_session_id"] != power_session_id:
                            continue
                        if name and name.casefold() not in " ".join(filter(None, (event["system_hostname"], event.get("display_name"), current.get("system_hostname"), current.get("display_name")))).casefold():
                            continue
                        records.append(event)
            return sorted(records, key=lambda event: (parse_utc(event["event_timestamp"]), event["laboratory_id"], event["device_id"], event["event_id"]))
