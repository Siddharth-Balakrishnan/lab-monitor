"""Durable central history and live snapshot state for one process."""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import secrets
import shutil
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from agent.storage.files import append_jsonl, atomic_json, read_json, read_jsonl
from heartbeat_node.store import valid_id
from shared.events import LAB_ID, parse_utc, utc_now, validate_event
from central_server.admin_credentials import hash_password, needs_rehash, validate_password, verify_password
from central_server.network_settings import validate_domains, validate_origin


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
        legacy_hash = credentials.get("admin_hash")
        password_hash = credentials.get("admin_password_hash")
        if ((not isinstance(legacy_hash, str) and not isinstance(password_hash, str))
                or (legacy_hash is not None and password_hash is not None)
                or (password_hash is not None and not password_hash.startswith("$argon2id$"))):
            raise ValueError("invalid administrator credential state; use the recovery CLI")
        if "network_domains" in config:
            try:
                validate_domains(config["network_domains"])
            except ValueError:
                raise ValueError("invalid stored network domain settings") from None
        migration = config.get("ingest_migration")
        if migration is not None and (not isinstance(migration, dict)
                or migration.get("state") not in {"staged", "committing", "complete", "rolling_back", "rolled_back"}
                or not isinstance(migration.get("nodes"), dict)):
            raise ValueError("invalid stored ingest migration state")
        if migration is not None:
            try:
                validate_origin(migration.get("target_url", ""), allow_empty=False)
                validate_origin(migration.get("old_url", ""))
                if any(not LAB_ID.fullmatch(lab_id) or not isinstance(item, dict)
                       or not isinstance(item.get("node_id"), str)
                       or item.get("state") not in {"pending", "prepared", "switched", "rolled_back", "retired"}
                       for lab_id, item in migration["nodes"].items()):
                    raise ValueError
            except (ValueError, TypeError):
                raise ValueError("invalid stored ingest migration details") from None
        self.threshold = config.get("node_unreachable_threshold_seconds", 90)
        if type(self.threshold) is not int or not 1 <= self.threshold <= 3600:
            raise ValueError("invalid node threshold")
        self.credentials = credentials
        self.config = config
        self.labs: dict[str, dict[str, Any]] = {}
        self.devices: dict[str, dict[str, dict[str, Any]]] = {}
        self.events: dict[str, dict[str, list[dict[str, Any]]]] = {}
        self.fingerprints: dict[str, dict[str, dict[str, str]]] = {}
        self.node_seen_mono: dict[str, float] = {}
        self.snapshot_complete: dict[str, bool] = {}
        self.parts: dict[str, dict[str, Any]] = {}
        self._load()
        self._reconcile_retired_migration_nodes()

    def _reconcile_retired_migration_nodes(self) -> None:
        """Make revoked nodes terminal in a migration after restart/recovery."""
        migration = self.config.get("ingest_migration")
        if not isinstance(migration, dict) or migration.get("state") in {"complete", "rolled_back"}:
            return
        nodes = dict(migration.get("nodes", {}))
        changed = False
        for lab_id, entry in self.credentials["nodes"].items():
            row = nodes.get(lab_id)
            if isinstance(row, dict) and entry.get("retired_at") and row.get("state") != "retired":
                nodes[lab_id] = {**row, "state": "retired", "retired_at": entry["retired_at"]}
                changed = True
        if not changed:
            return
        updated_migration = {**migration, "nodes": nodes}
        terminal = {"switched", "retired"} if migration.get("state") == "committing" else {"rolled_back", "retired"}
        if migration.get("state") in {"committing", "rolling_back"} and all(row.get("state") in terminal for row in nodes.values()):
            if migration["state"] == "committing":
                updated_migration.update(state="complete", completed_at=self.now())
            else:
                updated_migration.update(state="rolled_back", rolled_back_at=self.now())
        updated = {**self.config, "ingest_migration": updated_migration}
        atomic_json(self.directory / "config.json", updated)
        self.config = updated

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
            if not isinstance(lab, dict) or lab.get("laboratory_id") != lab_id:
                raise ValueError("invalid laboratory metadata")
            if lab.get("node_id") != entry.get("node_id"):
                if not entry.get("enrollment_id") or not isinstance(entry.get("node_id"), str):
                    raise ValueError("invalid laboratory metadata")
                lab = {**lab, "node_id": entry["node_id"], "node_enrollment_state": "enrolled"}
                atomic_json(lab_dir / "laboratory.json", lab)
            self.labs[lab_id] = lab
            # The credential registry is the commit point for a lab. If the
            # metadata write was interrupted after registry replacement, finish
            # the retirement marker from that durable authority on recovery.
            retired_at = entry.get("retired_at")
            if retired_at and not lab.get("retired_at"):
                lab = {**lab, "retired_at": retired_at}
                atomic_json(lab_dir / "laboratory.json", lab)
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
        return (isinstance(entry, dict) and entry.get("node_id") == node_id
                and not entry.get("retired_at") and isinstance(entry.get("token_hash"), str)
                and hmac.compare_digest(entry["token_hash"], digest(token)))

    def create_laboratory(self, lab_id: str, name: str, node_id: str | None, expected_device_count: int) -> str | None:
        """Register a lab; a node may be bound later through single-use enrollment."""
        if not LAB_ID.fullmatch(lab_id) or not isinstance(name, str) or not name.strip() or len(name.strip()) > 255:
            raise ValueError("invalid laboratory identifier or name")
        node_id = valid_id(node_id) if node_id else None
        if type(expected_device_count) is not int or not 0 <= expected_device_count <= 10_000:
            raise ValueError("expected device count must be between 0 and 10000")
        token = secrets.token_urlsafe(32) if node_id else None
        with self.lock:
            if lab_id in self.labs or (node_id and any(item.get("node_id") == node_id for item in self.credentials["nodes"].values())):
                raise ValueError("laboratory or node is already registered")
            lab_dir = self._lab_dir(lab_id)
            if lab_dir.exists():
                raise ValueError("laboratory storage path already exists")
            metadata = {"schema_version": 1, "laboratory_id": lab_id, "name": name.strip(),
                        "node_id": node_id, "expected_device_count": expected_device_count,
                        "created_at": self.now(), "retired_at": None,
                        "last_node_heartbeat_at": None, "last_snapshot_generated_at": None}
            atomic_json(lab_dir / "laboratory.json", metadata)
            (lab_dir / "devices").mkdir(mode=0o700)
            credentials = json.loads(json.dumps(self.credentials))
            credentials["nodes"][lab_id] = {"node_id": node_id, "token_hash": digest(token) if token else None, "retired_at": None}
            try:
                atomic_json(self.directory / "credentials.json", credentials)
            except OSError:
                # atomic_json may have completed os.replace before a directory
                # fsync error. Inspect the durable registry before cleanup.
                try:
                    persisted = read_json(self.directory / "credentials.json")
                except (OSError, ValueError):
                    raise
                committed = persisted.get("nodes", {}).get(lab_id) if isinstance(persisted, dict) else None
                expected_hash = digest(token) if token else None
                if not isinstance(committed, dict) or committed.get("token_hash") != expected_hash:
                    if not isinstance(committed, dict):
                        shutil.rmtree(lab_dir, ignore_errors=True)
                    raise
            self.credentials = credentials
            self.labs[lab_id] = metadata
            self.devices[lab_id] = {}
            self.events[lab_id] = {}
            self.fingerprints[lab_id] = {}
            self.snapshot_complete[lab_id] = False
            return token

    def update_laboratory(self, lab_id: str, *, name: str, expected_device_count: int) -> dict[str, Any]:
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 255:
            raise ValueError("invalid laboratory name")
        if type(expected_device_count) is not int or not 0 <= expected_device_count <= 10_000:
            raise ValueError("expected device count must be between 0 and 10000")
        with self.lock:
            current = self.labs.get(lab_id)
            if current is None:
                raise ValueError("laboratory not found")
            if current.get("retired_at"):
                raise ValueError("retired laboratories cannot be edited")
            updated = {**current, "name": name.strip(), "expected_device_count": expected_device_count}
            atomic_json(self._lab_dir(lab_id) / "laboratory.json", updated)
            self.labs[lab_id] = updated
            return dict(updated)

    def rotate_node_token(self, lab_id: str) -> str:
        """Revoke the old node token and return its replacement exactly once."""
        token = secrets.token_urlsafe(32)
        with self.lock:
            entry = self.credentials["nodes"].get(lab_id)
            if not isinstance(entry, dict) or entry.get("retired_at") or not entry.get("node_id"):
                raise ValueError("active laboratory node not found")
            credentials = json.loads(json.dumps(self.credentials))
            credentials["nodes"][lab_id]["token_hash"] = digest(token)
            atomic_json(self.directory / "credentials.json", credentials)
            self.credentials = credentials
        return token

    def retire_laboratory(self, lab_id: str) -> dict[str, Any]:
        """Revoke node access and mark the lab retired, retaining all history."""
        with self.lock:
            current = self.labs.get(lab_id)
            entry = self.credentials["nodes"].get(lab_id)
            if current is None or not isinstance(entry, dict):
                raise ValueError("laboratory not found")
            if current.get("retired_at"):
                return dict(current)
            retired_at = self.now()
            credentials = json.loads(json.dumps(self.credentials))
            credentials["nodes"][lab_id]["token_hash"] = None
            credentials["nodes"][lab_id]["retired_at"] = retired_at
            # The credential state is authoritative, so a partial metadata
            # write failure still immediately revokes the node and survives restart.
            atomic_json(self.directory / "credentials.json", credentials)
            updated = {**current, "retired_at": retired_at}
            self.credentials = credentials
            self.labs[lab_id] = updated
            atomic_json(self._lab_dir(lab_id) / "laboratory.json", updated)
            self._reconcile_retired_migration_nodes()
            self.node_seen_mono.pop(lab_id, None)
            self.snapshot_complete[lab_id] = False
            return dict(updated)

    def authenticate_admin(self, token: str) -> bool:
        if not isinstance(token, str) or not token or len(token) > 1024:
            return False
        with self.lock:
            stored_password = self.credentials.get("admin_password_hash")
            if isinstance(stored_password, str):
                if not verify_password(token, stored_password):
                    return False
                if needs_rehash(stored_password):
                    updated = {**self.credentials, "admin_password_hash": hash_password(token)}
                    try:
                        atomic_json(self.directory / "credentials.json", updated)
                    except OSError:
                        return False
                    self.credentials = updated
                return True

            # One-time safe migration: the existing high-entropy bearer token
            # becomes the initial password hash; the legacy digest is removed
            # with one atomic credentials-file replacement.
            legacy = self.credentials.get("admin_hash")
            if not isinstance(legacy, str) or not hmac.compare_digest(legacy, digest(token)):
                return False
            updated = {key: value for key, value in self.credentials.items() if key != "admin_hash"}
            updated["admin_password_hash"] = hash_password(token)
            try:
                atomic_json(self.directory / "credentials.json", updated)
            except OSError:
                return False
            self.credentials = updated
            return True

    def change_admin_password(self, current: str, replacement: str) -> bool:
        validate_password(replacement)
        with self.lock:
            encoded = self.credentials.get("admin_password_hash")
            if isinstance(encoded, str):
                valid = verify_password(current, encoded)
            else:
                legacy = self.credentials.get("admin_hash")
                valid = isinstance(legacy, str) and isinstance(current, str) and hmac.compare_digest(legacy, digest(current))
            if not valid:
                return False
            updated = {key: value for key, value in self.credentials.items() if key != "admin_hash"}
            updated["admin_password_hash"] = hash_password(replacement)
            atomic_json(self.directory / "credentials.json", updated)
            self.credentials = updated
            return True

    def recover_admin_password(self, replacement: str) -> None:
        """Replace the one administrator password without changing node auth."""
        encoded = hash_password(replacement)
        with self.lock:
            updated = {key: value for key, value in self.credentials.items() if key != "admin_hash"}
            updated["admin_password_hash"] = encoded
            atomic_json(self.directory / "credentials.json", updated)
            self.credentials = updated

    def update_network_settings(self, domains: dict[str, str], *, secure_cookies: bool) -> dict[str, Any]:
        domains = validate_domains(domains)
        if type(secure_cookies) is not bool:
            raise ValueError("secure cookie setting must be boolean")
        with self.lock:
            empty = {"admin_url": "", "ingest_url": "", "distribution_url": ""}
            previous = validate_domains(self.config.get("network_domains", empty))
            existing = self.config.get("ingest_migration")
            if existing and existing.get("state") in {"staged", "committing", "rolling_back"} and domains["ingest_url"] != existing.get("target_url"):
                raise ValueError("finish or roll back the current ingest migration first")
            updated = {**self.config, "network_domains": domains, "dashboard_secure_cookies": secure_cookies}
            if domains["ingest_url"] != previous["ingest_url"]:
                node_rows = {lab_id: {"node_id": self.labs[lab_id]["node_id"], "state": "pending"}
                             for lab_id in sorted(self.labs) if not self.labs[lab_id].get("retired_at") and self.labs[lab_id].get("node_id")}
                updated["ingest_migration"] = {
                    "migration_id": str(uuid4()), "old_url": previous["ingest_url"],
                    "target_url": domains["ingest_url"],
                    "state": "staged" if node_rows else "complete", "created_at": self.now(),
                    "nodes": node_rows,
                }
            atomic_json(self.directory / "config.json", updated)
            self.config = updated
            return self.network_settings()

    def network_settings(self) -> dict[str, Any]:
        with self.lock:
            empty = {"admin_url": "", "ingest_url": "", "distribution_url": ""}
            domains = validate_domains(self.config.get("network_domains", empty))
            migration = self.config.get("ingest_migration")
            secure = bool(self.config.get("dashboard_secure_cookies", False)) or domains["admin_url"].startswith("https://")
            return {"domains": domains, "secure_cookies": secure,
                    "migration": json.loads(json.dumps(migration)) if migration else None}

    def activate_ingest_migration(self) -> dict[str, Any]:
        with self.lock:
            migration = self.config.get("ingest_migration")
            if not isinstance(migration, dict) or migration.get("state") != "staged":
                raise ValueError("there is no staged ingest migration")
            updated_migration = {**migration, "state": "committing", "activated_at": self.now()}
            updated = {**self.config, "ingest_migration": updated_migration}
            atomic_json(self.directory / "config.json", updated)
            self.config = updated
            return self.network_settings()

    def rollback_ingest_migration(self) -> dict[str, Any]:
        with self.lock:
            migration = self.config.get("ingest_migration")
            if not isinstance(migration, dict) or migration.get("state") not in {"staged", "committing", "complete"}:
                raise ValueError("there is no rollback-capable ingest migration")
            updated_migration = {**migration, "state": "rolling_back", "rollback_started_at": self.now()}
            domains = {**self.config.get("network_domains", {}), "ingest_url": migration.get("old_url", "")}
            updated = {**self.config, "network_domains": domains, "ingest_migration": updated_migration}
            atomic_json(self.directory / "config.json", updated)
            self.config = updated
            return self.network_settings()

    def node_migration(self, lab_id: str, node_id: str) -> dict[str, Any] | None:
        with self.lock:
            migration = self.config.get("ingest_migration")
            if not isinstance(migration, dict) or migration.get("state") in {"complete", "rolled_back"}:
                return None
            node = migration.get("nodes", {}).get(lab_id)
            if not isinstance(node, dict) or node.get("node_id") != node_id:
                return None
            phase, state = migration["state"], node["state"]
            if phase == "staged":
                action = "prepare" if state == "pending" else None
            elif phase == "committing":
                action = "prepare" if state == "pending" else "switch" if state == "prepared" else None
            else:
                action = None if state == "rolled_back" else "rollback"
            return {"migration_id": migration["migration_id"], "phase": phase,
                    "action": action, "target_url": migration["target_url"], "state": state}

    def acknowledge_node_migration(self, lab_id: str, node_id: str, migration_id: str,
                                   state: str, active_url: str | None = None) -> dict[str, Any]:
        if state not in {"prepared", "switched", "rolled_back"}:
            raise ValueError("invalid migration acknowledgment")
        if active_url is not None:
            active_url = validate_origin(active_url, allow_empty=False)
        with self.lock:
            migration = self.config.get("ingest_migration")
            node = migration.get("nodes", {}).get(lab_id) if isinstance(migration, dict) else None
            if not migration or migration.get("migration_id") != migration_id or not node or node.get("node_id") != node_id:
                raise ValueError("migration is not registered for this node")
            current_state = node.get("state")
            phase = migration.get("state")
            if state == "prepared":
                if phase not in {"staged", "committing"} or current_state not in {"pending", "prepared"}:
                    raise ValueError("node cannot prepare in the current migration state")
            elif state == "switched":
                if phase != "committing" or current_state not in {"prepared", "switched"} or active_url != migration.get("target_url"):
                    raise ValueError("node switch acknowledgment does not match the staged target")
            elif phase != "rolling_back" or current_state not in {"pending", "prepared", "switched", "rolled_back"}:
                raise ValueError("node cannot roll back in the current migration state")

            updated_nodes = {**migration["nodes"], lab_id: {**node, "state": state, "acknowledged_at": self.now()}}
            updated_migration = {**migration, "nodes": updated_nodes}
            if phase == "committing" and all(item["state"] in {"switched", "retired"} for item in updated_nodes.values()):
                updated_migration.update(state="complete", completed_at=self.now())
            if phase == "rolling_back" and all(item["state"] in {"rolled_back", "retired"} for item in updated_nodes.values()):
                updated_migration.update(state="rolled_back", rolled_back_at=self.now())
            updated = {**self.config, "ingest_migration": updated_migration}
            atomic_json(self.directory / "config.json", updated)
            self.config = updated
            return self.network_settings()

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

    def register_enrolled_device(self, metadata: dict[str, Any]) -> None:
        """Durably register an administrator-authorized device enrollment."""
        lab_id = metadata.get("laboratory_id")
        device_id = valid_id(metadata.get("device_id"))
        if lab_id not in self.labs or self.labs[lab_id].get("retired_at"):
            raise ValueError("active laboratory not found")
        if metadata.get("enrollment_state") != "active" or not metadata.get("onboarded_at"):
            raise ValueError("invalid device enrollment metadata")
        with self.lock:
            existing = self.devices[lab_id].get(device_id)
            if existing:
                if existing.get("onboarding_source") == "device_enrollment":
                    return
                raise ValueError("device already exists in this laboratory")
            if any(device_id in devices for other, devices in self.devices.items() if other != lab_id):
                raise ValueError("device ID already belongs to another laboratory")
            atomic_json(self._device_dir(lab_id, device_id) / "device.json", metadata)
            self.devices[lab_id][device_id] = dict(metadata)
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
            pending_events = body.get("pending_historical_events")
            if pending_events is not None and (type(pending_events) is not int or not 0 <= pending_events <= 100_000_000):
                raise ValueError("invalid pending historical event count")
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
                if pending_events is not None:
                    lab["pending_historical_events"] = pending_events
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
            result["node_status"] = "RETIRED" if result.get("retired_at") else "ONLINE" if self.node_online(lab_id) else "UNREACHABLE"
            result["device_count"] = len(self.devices[lab_id])
            return result

    def device(self, lab_id: str, device_id: str) -> dict[str, Any]:
        with self.lock:
            result = dict(self.devices[lab_id][device_id])
            status = result.get("last_known_status", "UNKNOWN")
            if result.get("retired_at"):
                status = "RETIRED"
            elif not self.node_online(lab_id) or not self.snapshot_complete[lab_id] or result.get("last_snapshot_id") != self.labs[lab_id].get("last_snapshot_id"):
                status = "UNKNOWN"
            elif status == "ONLINE":
                age = result.get("last_heartbeat_age_seconds")
                snapshot_at = result.get("last_snapshot_generated_at")
                if age is None or snapshot_at is None or age + max(0, (parse_utc(self.now()) - parse_utc(snapshot_at)).total_seconds()) > self.threshold:
                    status = "UNREACHABLE"
            result["status"] = status
            result["event_count"] = len(self.events[lab_id][device_id])
            return result

    def set_device_display_name(self, lab_id: str, device_id: str, display_name: str) -> dict[str, Any]:
        device_id = valid_id(device_id)
        value = display_name.strip()
        if not value or len(value) > 255:
            raise ValueError("display name must contain 1..255 characters")
        with self.lock:
            metadata = self.devices.get(lab_id, {}).get(device_id)
            if not metadata:
                raise ValueError("computer not found in this laboratory")
            updated = {**metadata, "admin_display_name": value}
            atomic_json(self._device_dir(lab_id, device_id) / "device.json", updated)
            self.devices[lab_id][device_id] = updated
            return dict(updated)

    def summary(self) -> dict[str, int]:
        with self.lock:
            active_labs = [lab for lab in self.labs if not self.labs[lab].get("retired_at")]
            devices = [self.device(lab, device) for lab in active_labs for device in self.devices[lab]]
            return {"laboratories": len(active_labs), "nodes_online": sum(self.node_online(lab) for lab in active_labs), "nodes_unreachable": sum(not self.node_online(lab) for lab in active_labs), "devices": len(devices), **{key.lower().replace(" ", "_"): sum(device["status"] == key for device in devices) for key in ("ONLINE", "SHUTDOWN", "UNREACHABLE", "UNKNOWN", "NEVER SEEN")}}

    def catalog_revision(self) -> str:
        """Stable change marker for browser views of lab/device membership."""
        with self.lock:
            catalog = json.dumps({
                "laboratories": [{"id": lab_id, "name": self.labs[lab_id].get("name"),
                                  "expected": self.labs[lab_id].get("expected_device_count"),
                                  "retired": bool(self.labs[lab_id].get("retired_at"))}
                                 for lab_id in sorted(self.labs)],
                "devices": [[lab_id, device_id] for lab_id in sorted(self.labs)
                            for device_id in sorted(self.devices[lab_id])],
            }, sort_keys=True, separators=(",", ":"))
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
