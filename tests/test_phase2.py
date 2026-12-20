from __future__ import annotations

import json
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from agent.core.config import initialize_config
from agent.core.session import AgentSession
from agent.sync.http import HTTPTransport
from agent.sync.state import SyncState
from agent.sync.worker import NetworkWorker
from heartbeat_node.api import create_app
from heartbeat_node.cli import add_device, provision
from heartbeat_node.forwarding import ForwardingState
from heartbeat_node.store import NodeStore
from shared.events import new_event


class Boot:
    def __init__(self, token: str = "linux:boot-a", timestamp: str = "2026-12-19T08:00:00Z"):
        self.token = token
        self.timestamp = timestamp

    def boot_id(self) -> str:
        return self.token

    def boot_timestamp(self) -> str:
        return self.timestamp


class Clock:
    def __init__(self):
        self.value = 0.0

    def __call__(self) -> float:
        return self.value


def setup_node(tmp_path: Path, count: int = 1, clock: Clock | None = None):
    node_dir = tmp_path / "node"
    admin_file = tmp_path / "admin-token"
    provision(node_dir, "LAB-01", admin_file)
    agents = []
    for number in range(count):
        agent_dir = tmp_path / f"agent-{number}"
        token_file = tmp_path / f"device-{number}-token"
        cfg = initialize_config(agent_dir, laboratory_id="LAB-01", heartbeat_node_url="http://localhost:8000", credential_file=str(token_file), hostname=f"pc-{number}")
        add_device(node_dir, cfg.device_id, token_file)
        power = Boot(token=f"linux:boot-{number}")
        agent = AgentSession(agent_dir, cfg, power, clock=lambda: "2026-12-19T08:01:00Z")
        agents.append((agent_dir, cfg, power, agent))
    store = NodeStore(node_dir, monotonic=clock or time.monotonic)
    client = TestClient(create_app(node_dir, store=store))
    return node_dir, admin_file, store, client, agents


def admin_headers(admin_file: Path) -> dict[str, str]:
    return {"Authorization": "Bearer " + admin_file.read_text().strip()}


def test_multiple_agents_heartbeat_and_expiration(tmp_path: Path) -> None:
    clock = Clock()
    node_dir, admin, store, client, agents = setup_node(tmp_path, count=3, clock=clock)
    assert all(device["status"] == "NEVER SEEN" for device in client.get("/api/v1/devices", headers=admin_headers(admin)).json())
    for directory, cfg, power, agent in agents:
        agent.start()
        transport = HTTPTransport(cfg, client=client)
        worker = NetworkWorker(directory, cfg, agent, transport, monotonic=clock)
        worker.tick()
        assert SyncState(directory / "sync-state.json").pending(agent.events()) == []
        assert len(agent.events()) == 1  # acknowledged originals remain
    assert all(device["status"] == "ONLINE" for device in store.all_devices())
    clock.value = 91
    assert all(device["status"] == "UNREACHABLE" for device in store.all_devices())
    assert not list(node_dir.glob("devices/*/events/*.jsonl.incomplete-*"))


def test_late_shutdown_does_not_override_new_online_session(tmp_path: Path) -> None:
    clock = Clock()
    _, _, store, client, agents = setup_node(tmp_path, clock=clock)
    directory, cfg, power, agent = agents[0]
    old_start = agent.start()[0]
    old_shutdown = agent.confirmed_shutdown()
    power.token = "linux:new-boot"
    power.timestamp = "2026-12-20T08:00:00Z"
    new_start = agent.start()[-1]
    transport = HTTPTransport(cfg, client=client)
    transport.send_events([old_start, new_start])
    transport.send_heartbeat(power.token)
    transport.send_events([old_shutdown])
    assert store.device(cfg.device_id)["status"] == "ONLINE"
    clock.value = 91
    assert store.device(cfg.device_id)["status"] == "UNREACHABLE"


def test_lost_ack_duplicate_and_node_restart(tmp_path: Path) -> None:
    node_dir, _, store, client, agents = setup_node(tmp_path)
    directory, cfg, _, agent = agents[0]
    events = agent.start()
    transport = HTTPTransport(cfg, client=client)
    assert transport.send_events(events) == [events[0]["event_id"]]
    # Simulate a lost response: no agent state update, then retransmit.
    assert transport.send_events(events) == [events[0]["event_id"]]
    assert len(store.device_events(cfg.device_id)) == 1
    assert len(NodeStore(node_dir).device_events(cfg.device_id)) == 1
    sync = SyncState(directory / "sync-state.json")
    sync.synchronize(agent.events(), transport)
    assert len(agent.events()) == 1


def test_network_disconnection_recovery_and_agent_restart(tmp_path: Path) -> None:
    _, _, store, client, agents = setup_node(tmp_path)
    directory, cfg, power, agent = agents[0]
    agent.start()

    class Offline:
        def send_heartbeat(self, *args):
            raise httpx.ConnectError("offline")

        def send_events(self, events):
            raise httpx.ConnectError("offline")

    worker = NetworkWorker(directory, cfg, agent, Offline())
    worker.tick()
    assert len(worker.state.pending(agent.events())) == 1
    assert len(agent.events()) == 1
    resumed = AgentSession(directory, cfg, power)
    assert resumed.start() == []
    transport = HTTPTransport(cfg, client=client)
    NetworkWorker(directory, cfg, resumed, transport).tick()
    assert len(store.device_events(cfg.device_id)) == 1
    assert SyncState(directory / "sync-state.json").pending(resumed.events()) == []


def test_same_worker_retries_after_network_recovery(tmp_path: Path) -> None:
    clock = Clock()
    _, _, store, client, agents = setup_node(tmp_path, clock=clock)
    directory, cfg, _, agent = agents[0]
    agent.start()
    live = HTTPTransport(cfg, client=client)

    class Switch:
        online = False

        def send_heartbeat(self, power_session_id):
            if not self.online:
                raise httpx.ConnectError("offline")
            return live.send_heartbeat(power_session_id)

        def send_events(self, events):
            if not self.online:
                raise httpx.ConnectError("offline")
            return live.send_events(events)

    switch = Switch()
    worker = NetworkWorker(directory, cfg, agent, switch, monotonic=clock, jitter=lambda: 0)
    worker.tick()
    assert store.device(cfg.device_id)["status"] == "NEVER SEEN"
    assert len(worker.state.pending(agent.events())) == 1
    switch.online = True
    clock.value = 3
    worker.tick()
    assert store.device(cfg.device_id)["status"] == "ONLINE"
    assert worker.state.pending(agent.events()) == []


def test_node_restart_does_not_restore_live_heartbeat(tmp_path: Path) -> None:
    node_dir, _, store, client, agents = setup_node(tmp_path)
    directory, cfg, power, agent = agents[0]
    agent.start()
    HTTPTransport(cfg, client=client).send_heartbeat(power.token)
    assert store.device(cfg.device_id)["status"] == "ONLINE"
    assert NodeStore(node_dir).device(cfg.device_id)["status"] == "UNKNOWN"


def test_invalid_auth_payload_and_path(tmp_path: Path) -> None:
    _, admin, store, client, agents = setup_node(tmp_path)
    _, cfg, _, agent = agents[0]
    event = agent.start()[0]
    body = {"schema_version": 1, "laboratory_id": "LAB-01", "device_id": cfg.device_id, "events": [event]}
    assert client.post("/api/v1/events/batch", json=body).status_code == 401
    assert client.post("/api/v1/events/batch", json=body, headers={"Authorization": "Bearer wrong"}).status_code == 401
    token = Path(cfg.credential_file).read_text().strip()
    headers = {"Authorization": "Bearer " + token}
    bad = dict(body, laboratory_id="OTHER")
    assert client.post("/api/v1/events/batch", json=bad, headers=headers).status_code == 400
    bad = dict(body, device_id="../escape")
    assert client.post("/api/v1/events/batch", json=bad, headers=headers).status_code == 400
    malformed = dict(event, event_type="bogus")
    response = client.post("/api/v1/events/batch", json=dict(body, events=[malformed]), headers=headers)
    assert response.status_code == 200 and response.json()["acknowledged_event_ids"] == []
    assert response.json()["rejected"]
    assert client.get("/api/v1/devices/../escape", headers=admin_headers(admin)).status_code in (400, 404)
    assert store.device_events(cfg.device_id) == []
    assert client.post("/api/v1/events/batch", json=dict(body, events=[event] * 101), headers=headers).status_code == 400
    assert client.post("/api/v1/events/batch", content=b"x" * 1_048_577, headers={**headers, "content-type": "application/json"}).status_code == 413
    assert "admin_hash" not in json.dumps(client.get("/api/v1/devices", headers=admin_headers(admin)).json())


def test_concurrent_requests_one_durable_record_per_event(tmp_path: Path) -> None:
    node_dir, _, store, client, agents = setup_node(tmp_path)
    _, cfg, _, agent = agents[0]
    first = agent.start()[0]
    events = [dict(first, event_id=str(uuid4())) for _ in range(20)]
    token = Path(cfg.credential_file).read_text().strip()
    headers = {"Authorization": "Bearer " + token}

    def submit(event):
        return client.post("/api/v1/events/batch", headers=headers, json={"schema_version": 1, "laboratory_id": "LAB-01", "device_id": cfg.device_id, "events": [event]})

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(submit, events + events))
    assert all(result.status_code == 200 for result in results)
    assert len(store.device_events(cfg.device_id)) == 20
    assert len(NodeStore(node_dir).device_events(cfg.device_id)) == 20


def test_interrupted_node_jsonl_tail_archived(tmp_path: Path) -> None:
    node_dir, _, store, client, agents = setup_node(tmp_path)
    _, cfg, _, agent = agents[0]
    HTTPTransport(cfg, client=client).send_events(agent.start())
    event_file = next((node_dir / "devices" / cfg.device_id / "events").glob("*.jsonl"))
    with event_file.open("ab") as stream:
        stream.write(b'{"incomplete":')
    recovered = NodeStore(node_dir)
    assert len(recovered.device_events(cfg.device_id)) == 1
    assert list(event_file.parent.glob("*.incomplete-*"))


def test_shutdown_sync_budget_and_offline_retention(tmp_path: Path) -> None:
    _, _, _, _, agents = setup_node(tmp_path)
    directory, cfg, _, agent = agents[0]
    agent.start()
    agent.confirmed_shutdown()

    class Offline:
        def send_events(self, events, *, timeout=None):
            raise httpx.ConnectError("offline")

    worker = NetworkWorker(directory, cfg, agent, Offline())
    started = time.monotonic()
    worker.shutdown_sync(0.05)
    assert time.monotonic() - started < 0.5
    assert len(worker.state.pending(agent.events())) == 2
    assert [event["event_type"] for event in agent.events()] == ["startup", "shutdown"]


def test_shutdown_sync_request_timeout_is_bounded(tmp_path: Path) -> None:
    _, _, _, _, agents = setup_node(tmp_path)
    directory, cfg, _, agent = agents[0]
    agent.start()
    agent.confirmed_shutdown()

    class Slow:
        def send_events(self, events, *, timeout=None):
            assert timeout is not None and timeout <= 0.2
            time.sleep(timeout)
            raise httpx.ReadTimeout("timed out")

    worker = NetworkWorker(directory, cfg, agent, Slow())
    started = time.monotonic()
    worker.shutdown_sync(0.1)
    assert time.monotonic() - started < 0.35
    assert len(worker.state.pending(agent.events())) == 2


def test_forwarding_cursor_persists_without_central_transport(tmp_path: Path) -> None:
    node_dir, _, _, client, agents = setup_node(tmp_path)
    _, cfg, _, agent = agents[0]
    HTTPTransport(cfg, client=client).send_events(agent.start())
    event = agent.events()[0]
    cursor = ForwardingState(node_dir / "forwarding-state" / "state.json")
    assert cursor.pending([event]) == [event]
    cursor.acknowledge([event], [event["event_id"]])
    assert ForwardingState(cursor.path).pending([event]) == []
    assert len(agent.events()) == 1


def test_end_to_end_local_http_server(tmp_path: Path) -> None:
    node_dir, admin, _, _, agents = setup_node(tmp_path, count=2)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(node_dir), host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started
        for directory, cfg, power, agent in agents:
            cfg_data = cfg.to_dict()
            cfg_data["heartbeat_node_url"] = f"http://127.0.0.1:{port}"
            from agent.core.config import Config
            live_cfg = Config.from_dict(cfg_data)
            agent.config = live_cfg
            agent.start()
            NetworkWorker(directory, live_cfg, agent, HTTPTransport(live_cfg)).tick()
        response = httpx.get(f"http://127.0.0.1:{port}/api/v1/devices", headers=admin_headers(admin), timeout=3)
        assert response.status_code == 200
        assert len(response.json()) == 2
        assert all(device["status"] == "ONLINE" for device in response.json())
        assert all(len(agent.events()) == 1 for _, _, _, agent in agents)
    finally:
        server.should_exit = True
        thread.join(timeout=5)
