"""Independent node-to-central HTTP worker with durable acknowledgments."""

from __future__ import annotations

import json
import logging
import random
import threading
import time
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

import httpx

from agent.storage.files import read_json
from central_server.network_settings import validate_origin
from heartbeat_node.forwarding import ForwardingState
from heartbeat_node.store import NodeStore
from shared.events import utc_now


class HTTPCentralForwarder:
    def __init__(self, url: str, credential_file: Path, node_id: str, *, client: httpx.Client | None = None, timeout: float = 5.0):
        self.url = url.rstrip("/")
        self.credential_file = credential_file
        self.node_id = node_id
        self.client = client or httpx.Client()
        self.owns_client = client is None
        self.timeout = timeout

    def close(self) -> None:
        if self.owns_client:
            self.client.close()

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        return self._post_to(self.url, path, body)

    def _post_to(self, url: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
        url = validate_origin(url, allow_empty=False)
        token = self.credential_file.read_text(encoding="utf-8").strip()
        if not token:
            raise ValueError("empty central credential")
        response = self.client.post(url.rstrip("/") + path, json=body,
                                    headers={"Authorization": f"Bearer {token}"}, timeout=self.timeout,
                                    follow_redirects=False)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or data.get("schema_version") != 1:
            raise ValueError("invalid central response")
        return data

    def send_events(self, laboratory_id: str, events: list[dict[str, Any]]) -> list[str]:
        response = self._post("/api/v1/nodes/events/batch", {"schema_version": 1, "laboratory_id": laboratory_id, "node_id": self.node_id, "events": events})
        ids = response.get("acknowledged_event_ids")
        if not isinstance(ids, list) or not all(isinstance(value, str) for value in ids):
            raise ValueError("invalid central acknowledgment")
        return ids

    def send_snapshot(self, body: dict[str, Any]) -> None:
        self._post("/api/v1/nodes/heartbeat", body)

    def migration(self, laboratory_id: str) -> dict[str, Any] | None:
        response = self._post("/api/v1/nodes/config", {"schema_version": 1,
                             "laboratory_id": laboratory_id, "node_id": self.node_id})
        value = response.get("migration")
        if value is not None and (not isinstance(value, dict) or not isinstance(value.get("migration_id"), str)):
            raise ValueError("invalid central migration instruction")
        return value

    def retired_devices(self, laboratory_id: str) -> list[str]:
        response = self._post("/api/v1/nodes/config", {"schema_version": 1,
                             "laboratory_id": laboratory_id, "node_id": self.node_id})
        value = response.get("retired_device_ids", [])
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError("invalid central device retirement instruction")
        return value

    def verify_migration_target(self, target_url: str, laboratory_id: str, migration_id: str) -> None:
        response = self._post_to(target_url, "/api/v1/nodes/config", {
            "schema_version": 1, "laboratory_id": laboratory_id, "node_id": self.node_id,
        })
        migration = response.get("migration")
        if not isinstance(migration, dict) or migration.get("migration_id") != migration_id:
            raise ValueError("target ingress did not confirm this migration")

    def acknowledge_migration(self, laboratory_id: str, migration_id: str, state: str,
                              *, active_url: str | None = None) -> None:
        body: dict[str, Any] = {"schema_version": 1, "laboratory_id": laboratory_id,
                                "node_id": self.node_id, "migration_id": migration_id,
                                "state": state}
        if active_url is not None:
            body["active_url"] = active_url
        self._post("/api/v1/nodes/config/ack", body)

    def prepare_device_enrollment(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._post("/api/v1/nodes/devices/enrollment/prepare", body)

    def commit_device_enrollment(self, laboratory_id: str, device_id: str, request_id: str) -> None:
        self._post("/api/v1/nodes/devices/enrollment/commit", {
            "schema_version": 1, "laboratory_id": laboratory_id, "node_id": self.node_id,
            "device_id": device_id, "request_id": request_id})

    def confirm_device_credential(self, laboratory_id: str, device_id: str, token_hash: str) -> None:
        self._post("/api/v1/nodes/devices/credential/confirm", {
            "schema_version": 1, "laboratory_id": laboratory_id, "node_id": self.node_id,
            "device_id": device_id, "token_hash": token_hash})

    def acknowledge_device_retirements(self, laboratory_id: str, device_ids: list[str]) -> None:
        self._post("/api/v1/nodes/devices/revocations/ack", {
            "schema_version": 1, "laboratory_id": laboratory_id, "node_id": self.node_id,
            "device_ids": device_ids})

    def fetch_crl(self) -> bytes:
        response = self.client.get(self.url + "/api/v1/pki/crl.pem", timeout=self.timeout,
                                   follow_redirects=False)
        response.raise_for_status()
        if len(response.content) > 1_048_576:
            raise ValueError("central revocation list is too large")
        return response.content


class NodeCentralWorker:
    def __init__(self, store: NodeStore, forwarder: HTTPCentralForwarder, *, monotonic: Callable[[], float] = time.monotonic, jitter: Callable[[], float] = random.random):
        self.store = store
        self.forwarder = forwarder
        self.state = ForwardingState(store.directory / "forwarding-state" / "state.json")
        self.monotonic = monotonic
        self.jitter = jitter
        self.lock = threading.Lock()
        self.next_status = 0.0
        self.next_events = 0.0
        self.status_delay = 2.0
        self.events_delay = 2.0
        self.status_interval = store.config.get("central_heartbeat_interval_seconds", 30)
        self.events_interval = store.config.get("forward_interval_seconds", 60)
        self.next_migration = 0.0
        self.migration_interval = min(30.0, float(self.status_interval))
        self.migration_delay = 2.0
        self.next_enrollment_sync = 0.0
        self.enrollment_delay = 2.0
        self.next_crl = 0.0
        self.crl_delay = 2.0
        self.logger = logging.getLogger("lab_monitor.node.forwarding")

    def _record_failure(self, stage: str, exc: Exception) -> None:
        try:
            self.state.mark_failure(stage, type(exc).__name__)
        except OSError:
            self.logger.error("central %s failure state could not be persisted", stage)

    def _migration_state(self) -> dict[str, Any]:
        return read_json(self.store.directory / "forwarding-state" / "domain-migration.json",
                         {"schema_version": 1, "migration_id": None, "state": "idle"})

    def _save_migration_state(self, state: dict[str, Any]) -> None:
        from agent.storage.files import atomic_json
        atomic_json(self.store.directory / "forwarding-state" / "domain-migration.json", state)

    def _process_migration(self) -> None:
        migration = self.forwarder.migration(self.store.lab_id)
        if migration is None or migration.get("action") is None:
            return
        migration_id = migration["migration_id"]
        target = migration.get("target_url")
        if not isinstance(target, str) or not target:
            raise ValueError("central migration target is missing")
        local = self._migration_state()
        if migration["action"] == "prepare":
            if local.get("migration_id") != migration_id or local.get("state") not in {"prepared", "switched"}:
                self.forwarder.verify_migration_target(target, self.store.lab_id, migration_id)
                local = {"schema_version": 1, "migration_id": migration_id,
                         "state": "prepared", "previous_url": self.store.config.get("central_url"),
                         "target_url": target}
                self._save_migration_state(local)
            self.forwarder.acknowledge_migration(self.store.lab_id, migration_id, "prepared")
            if migration.get("phase") != "committing":
                return
            migration = self.forwarder.migration(self.store.lab_id)
            if not migration or migration.get("action") != "switch":
                return
        if migration["action"] == "switch":
            local = self._migration_state()
            if local.get("migration_id") != migration_id or not local.get("previous_url"):
                raise ValueError("node has no durable migration rollback point")
            if local.get("state") != "switched":
                self.store.set_central_url(target)
                self.forwarder.url = target.rstrip("/")
                local.update(state="switched", switched_at=utc_now())
                self._save_migration_state(local)
            self.forwarder.acknowledge_migration(self.store.lab_id, migration_id, "switched", active_url=target)
            return
        if migration["action"] == "rollback":
            local = self._migration_state()
            previous = local.get("previous_url") if local.get("migration_id") == migration_id else None
            if previous:
                self.store.set_central_url(previous)
                self.forwarder.url = previous.rstrip("/")
            self.forwarder.acknowledge_migration(self.store.lab_id, migration_id, "rolled_back")
            self._save_migration_state({"schema_version": 1, "migration_id": migration_id,
                                        "state": "rolled_back", "previous_url": previous})

    def _snapshot(self) -> list[dict[str, Any]]:
        devices = [item for item in self.store.all_devices() if not item.get("retired_at")]
        pending_event_count = len(self.state.pending(self.store.all_events()))
        pages = [devices[index:index + 50] for index in range(0, len(devices), 50)] or [[]]
        snapshot_id = str(uuid4())
        generated_at = utc_now()
        return [{"schema_version": 1, "laboratory_id": self.store.lab_id, "node_id": self.store.config["node_id"], "snapshot_id": snapshot_id, "generated_at": generated_at, "software_version": "0.3.0", "pending_historical_events": pending_event_count, "part_index": index, "part_count": len(pages), "devices": page} for index, page in enumerate(pages)]

    def _pending_batch(self) -> list[dict[str, Any]]:
        pending = self.state.pending(self.store.all_events())
        batch: list[dict[str, Any]] = []
        size = 0
        for event in pending:
            amount = len(json.dumps(event, separators=(",", ":")).encode("utf-8"))
            if batch and (len(batch) >= 100 or size + amount > 900_000):
                break
            batch.append(event)
            size += amount
        return batch

    def tick(self) -> None:
        if not self.lock.acquire(blocking=False):
            return
        try:
            now = self.monotonic()
            configured_url = self.store.config.get("central_url")
            if isinstance(configured_url, str) and configured_url and hasattr(self.forwarder, "url"):
                self.forwarder.url = configured_url.rstrip("/")
            if now >= self.next_migration and callable(getattr(self.forwarder, "migration", None)):
                try:
                    self._process_migration()
                    self.state.mark_success("migration")
                    self.migration_delay = 2.0
                    self.next_migration = now + self.migration_interval
                except Exception as exc:
                    self.logger.warning("central domain migration failed: %s", type(exc).__name__)
                    self._record_failure("migration", exc)
                    migration_state = self._migration_state()
                    previous_url = migration_state.get("previous_url")
                    if isinstance(previous_url, str) and previous_url and hasattr(self.forwarder, "url"):
                        self.forwarder.url = previous_url.rstrip("/")
                    self.next_migration = now + self.migration_delay * (1 + 0.2 * self.jitter())
                    self.migration_delay = min(60.0, self.migration_delay * 2)
            if now >= self.next_status:
                try:
                    for part in self._snapshot():
                        self.forwarder.send_snapshot(part)
                    self.state.mark_status_success()
                    self.status_delay = 2.0
                    self.next_status = now + self.status_interval
                except Exception as exc:
                    self.logger.warning("central status sync failed: %s", type(exc).__name__)
                    self._record_failure("status", exc)
                    self.next_status = now + self.status_delay * (1 + 0.2 * self.jitter())
                    self.status_delay = min(60, self.status_delay * 2)
            if now >= self.next_enrollment_sync and callable(getattr(self.forwarder, "commit_device_enrollment", None)):
                try:
                    retired_ids = self.forwarder.retired_devices(self.store.lab_id)
                    for device_id in retired_ids:
                        self.store.retire_device_local(device_id)
                    if retired_ids and callable(getattr(self.forwarder, "acknowledge_device_retirements", None)):
                        self.forwarder.acknowledge_device_retirements(self.store.lab_id, retired_ids)
                    for item in self.store.pending_enrollments():
                        self.forwarder.commit_device_enrollment(self.store.lab_id, item["device_id"], item["request_id"])
                        self.store.complete_enrollment_commit(item["request_id"])
                    for device_id, token_hash in self.store.pending_credential_acks().items():
                        self.forwarder.confirm_device_credential(self.store.lab_id, device_id, token_hash)
                        self.store.clear_credential_ack(device_id, token_hash)
                    self.state.mark_success("enrollment")
                    self.enrollment_delay = 2.0
                    self.next_enrollment_sync = now + min(30.0, float(self.status_interval))
                except Exception as exc:
                    self.logger.warning("central device enrollment acknowledgment failed: %s", type(exc).__name__)
                    self._record_failure("enrollment", exc)
                    self.next_enrollment_sync = now + self.enrollment_delay * (1 + 0.2 * self.jitter())
                    self.enrollment_delay = min(60.0, self.enrollment_delay * 2)
            if now >= self.next_crl and callable(getattr(self.forwarder, "fetch_crl", None)):
                try:
                    ca_path = self.store.config.get("tls_ca_file")
                    if ca_path:
                        from shared.revocation import persist_crl
                        persist_crl(Path(ca_path), self.store.directory / "pki" / "crl.pem",
                                    self.forwarder.fetch_crl())
                    self.state.mark_success("crl")
                    self.crl_delay = 2.0
                    self.next_crl = now + 300.0
                except Exception as exc:
                    self.logger.warning("central CRL refresh failed: %s", type(exc).__name__)
                    self._record_failure("crl", exc)
                    self.next_crl = now + self.crl_delay * (1 + 0.2 * self.jitter())
                    self.crl_delay = min(300.0, self.crl_delay * 2)
            if now >= self.next_events:
                try:
                    batch = self._pending_batch()
                    if batch:
                        ids = self.forwarder.send_events(self.store.lab_id, batch)
                        self.state.acknowledge(batch, ids)
                        self.next_events = now if self._pending_batch() else now + self.events_interval
                    else:
                        self.next_events = now + self.events_interval
                    self.events_delay = 2.0
                except Exception as exc:
                    self.logger.warning("central event sync failed: %s", type(exc).__name__)
                    self._record_failure("events", exc)
                    self.next_events = now + self.events_delay * (1 + 0.2 * self.jitter())
                    self.events_delay = min(60, self.events_delay * 2)
        finally:
            self.lock.release()
