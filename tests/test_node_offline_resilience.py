"""Simulated long outages; no real time waits or pilot storage mutation."""

from __future__ import annotations

from pathlib import Path

from heartbeat_node.central import NodeCentralWorker
from heartbeat_node.dashboard_data import diagnostics, event_rows
from heartbeat_node.forwarding import ForwardingState
from heartbeat_node.store import NodeStore
from shared.events import new_event
from tests.test_phase2 import setup_node


class Clock:
    value = 0.0

    def __call__(self) -> float:
        return self.value


class RecoveringForwarder:
    def __init__(self) -> None:
        self.connected = False
        self.partial = False
        self.received: dict[str, dict] = {}

    def send_snapshot(self, body: dict) -> None:
        if not self.connected:
            raise ConnectionError("isolated simulated outage")

    def send_events(self, laboratory_id: str, events: list[dict]) -> list[str]:
        if not self.connected:
            raise ConnectionError("isolated simulated outage")
        for event in events:
            self.received.setdefault(event["event_id"], event)
        return [events[0]["event_id"]] if self.partial else [event["event_id"] for event in events]


def _event(device_id: str, kind: str, timestamp: str, session: str) -> dict:
    return new_event(device_id=device_id, laboratory_id="LAB-01", system_hostname="pc-0",
                     display_name=None, operating_system="linux", power_session_id=session,
                     event_type=kind, event_timestamp=timestamp,
                     timestamp_source="os_boot_time" if kind == "startup" else "os_shutdown_notification")


def test_seven_day_central_outage_retains_originals_and_recovers_once(tmp_path: Path) -> None:
    node_dir, _, store, _, agents = setup_node(tmp_path)
    _, cfg, _, _ = agents[0]
    records = [_event(cfg.device_id, "startup", "2026-12-01T08:00:00Z", "boot-a"),
               _event(cfg.device_id, "shutdown", "2026-12-01T10:00:00Z", "boot-a"),
               _event(cfg.device_id, "startup", "2026-12-08T08:00:00Z", "boot-b")]
    store.ingest_events(cfg.device_id, records[:2])
    clock = Clock()
    forwarder = RecoveringForwarder()
    worker = NodeCentralWorker(store, forwarder, monotonic=clock, jitter=lambda: 0)
    for seconds in (0, 4 * 3600, 24 * 3600, 7 * 86400, 8 * 86400):
        clock.value = seconds
        worker.tick()
    store.ingest_events(cfg.device_id, records[2:])
    assert len(event_rows(store)) == 3
    assert diagnostics(store)["pending"] == 3
    failure = ForwardingState(node_dir / "forwarding-state" / "state.json").read()["last_failure"]
    assert failure["stage"] == "events" and failure["error_type"] == "ConnectionError"
    restored = NodeStore(node_dir)
    recovered = NodeCentralWorker(restored, forwarder, monotonic=clock, jitter=lambda: 0)
    forwarder.connected = True
    forwarder.partial = True
    recovered.tick()
    assert len(ForwardingState(node_dir / "forwarding-state" / "state.json").pending(restored.all_events())) == 2
    forwarder.partial = False
    recovered.tick()
    recovered.tick()  # repeated submission after lost/partial acknowledgment
    assert diagnostics(restored)["pending"] == 0
    assert len(forwarder.received) == 3
    assert {item["event_id"]: item for item in restored.all_events()} == forwarder.received
    assert [item["event_timestamp"] for item in restored.all_events()] == [item["event_timestamp"] for item in records]


def test_failed_durable_acknowledgment_never_deletes_local_events(tmp_path: Path, monkeypatch) -> None:
    node_dir, _, store, _, agents = setup_node(tmp_path)
    _, cfg, _, _ = agents[0]
    event = _event(cfg.device_id, "startup", "2026-12-01T08:00:00Z", "boot-a")
    store.ingest_events(cfg.device_id, [event])
    clock = Clock()
    forwarder = RecoveringForwarder()
    forwarder.connected = True
    worker = NodeCentralWorker(store, forwarder, monotonic=clock, jitter=lambda: 0)
    import heartbeat_node.forwarding as forwarding_module
    original = forwarding_module.atomic_json
    def fail_once(path: Path, value: dict) -> None:
        if path.name == "state.json" and value.get("acknowledged_event_ids"):
            raise OSError("simulated full storage")
        original(path, value)
    monkeypatch.setattr(forwarding_module, "atomic_json", fail_once)
    worker.tick()
    assert len(store.device_events(cfg.device_id)) == 1
    assert ForwardingState(node_dir / "forwarding-state" / "state.json").pending(store.all_events()) == [event]
    monkeypatch.setattr(forwarding_module, "atomic_json", original)
    clock.value = 10
    worker.tick()
    assert ForwardingState(node_dir / "forwarding-state" / "state.json").pending(store.all_events()) == []
    assert len(forwarder.received) == 1


def test_retired_device_pending_history_survives_node_restart(tmp_path: Path) -> None:
    node_dir, _, store, _, agents = setup_node(tmp_path)
    _, cfg, _, _ = agents[0]
    event = _event(cfg.device_id, "startup", "2026-12-01T08:00:00Z", "boot-a")
    store.ingest_events(cfg.device_id, [event])
    store.retire_device_local(cfg.device_id)
    restarted = NodeStore(node_dir)
    assert cfg.device_id not in restarted.devices
    assert restarted.all_events() == [event]
    assert not restarted.authenticate(cfg.device_id, "invalid")
    forwarder = RecoveringForwarder()
    forwarder.connected = True
    NodeCentralWorker(restarted, forwarder, monotonic=Clock(), jitter=lambda: 0).tick()
    assert forwarder.received[event["event_id"]] == event
