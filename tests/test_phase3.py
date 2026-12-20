from __future__ import annotations

import csv
import io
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

from agent.core.config import Config, initialize_config
from agent.core.session import AgentSession
from agent.sync.http import HTTPTransport
from agent.sync.worker import NetworkWorker
from central_server.api import create_app as central_app
from central_server.cli import add_lab, initialize
from central_server.store import CentralStore
from heartbeat_node.api import create_app as node_app
from heartbeat_node.central import HTTPCentralForwarder, NodeCentralWorker
from heartbeat_node.cli import add_device, configure_central, provision
from heartbeat_node.store import NodeStore
from shared.events import utc_now
from shared.events import parse_utc, utc_string
from datetime import timedelta


class Boot:
    def __init__(self, token: str):
        self.token = token
        self.timestamp = "2026-12-19T08:00:00Z"

    def boot_id(self) -> str:
        return self.token

    def boot_timestamp(self) -> str:
        return self.timestamp


class Clock:
    value = 0.0

    def __call__(self) -> float:
        return self.value


def setup(tmp_path: Path, *, count: int = 2, clock: Clock | None = None):
    central_dir = tmp_path / "central"
    admin_file = tmp_path / "central-admin"
    initialize(central_dir, admin_file)
    labs = []
    for number in range(count):
        lab_id = f"LAB-{number + 1:02d}"
        node_dir = tmp_path / f"node-{number}"
        provision(node_dir, lab_id, tmp_path / f"node-admin-{number}")
        node_id = json.loads((node_dir / "config.json").read_text())["node_id"]
        token_file = tmp_path / f"node-central-token-{number}"
        add_lab(central_dir, lab_id, f"Laboratory {number + 1}", node_id, token_file)
        configure_central(node_dir, "http://localhost:8100", token_file)
        agents = []
        for device_number in range(2):
            directory = tmp_path / f"agent-{number}-{device_number}"
            device_token = tmp_path / f"device-token-{number}-{device_number}"
            config = initialize_config(directory, laboratory_id=lab_id, heartbeat_node_url="http://localhost:8000", credential_file=str(device_token), hostname=f"lab{number}-pc{device_number}")
            add_device(node_dir, config.device_id, device_token)
            power = Boot(f"linux:{number}-{device_number}")
            agent = AgentSession(directory, config, power, clock=utc_now)
            agents.append((directory, config, power, agent))
        store = NodeStore(node_dir, monotonic=clock or time.monotonic)
        labs.append((lab_id, node_dir, store, agents))
    central = CentralStore(central_dir, monotonic=clock or time.monotonic)
    client = TestClient(central_app(central_dir, store=central))
    return central_dir, admin_file, central, client, labs


def admin_headers(path: Path) -> dict[str, str]:
    return {"Authorization": "Bearer " + path.read_text().strip()}


def forwarder(node_dir: Path, client: TestClient) -> HTTPCentralForwarder:
    config = json.loads((node_dir / "config.json").read_text())
    return HTTPCentralForwarder(config["central_url"], Path(config["central_credential_file"]), config["node_id"], client=client)


def ingest_agent(node_dir: Path, store: NodeStore, agent: AgentSession) -> None:
    agent.start()
    client = TestClient(node_app(node_dir, store=store))
    transport = HTTPTransport(agent.config, client=client)
    NetworkWorker(agent.directory, agent.config, agent, transport).tick()


def test_multiple_labs_devices_and_forwarding(tmp_path: Path) -> None:
    _, admin, central, client, labs = setup(tmp_path)
    for lab_id, node_dir, store, agents in labs:
        for _, _, _, agent in agents:
            ingest_agent(node_dir, store, agent)
        NodeCentralWorker(store, forwarder(node_dir, client)).tick()
        assert central.lab(lab_id)["node_status"] == "ONLINE"
    summary = client.get("/api/v1/summary", headers=admin_headers(admin)).json()
    assert summary["laboratories"] == 2 and summary["nodes_online"] == 2
    assert summary["devices"] == 4 and summary["online"] == 4
    assert client.get("/api/v1/events", headers=admin_headers(admin)).json()["total"] == 4
    for _, _, store, agents in labs:
        assert len(store.all_events()) == 2
        assert all(len(agent.events()) == 1 for _, _, _, agent in agents)


def test_outage_backlog_lost_ack_node_restart_and_central_restart(tmp_path: Path) -> None:
    central_dir, admin, central, client, labs = setup(tmp_path, count=1)
    lab_id, node_dir, store, agents = labs[0]
    for _, _, _, agent in agents:
        ingest_agent(node_dir, store, agent)

    class LostAck:
        def __init__(self):
            self.live = forwarder(node_dir, client)
            self.fail = True

        def send_snapshot(self, body):
            if self.fail:
                raise httpx.ConnectError("central offline")
            return self.live.send_snapshot(body)

        def send_events(self, laboratory_id, events):
            if self.fail is True:
                raise httpx.ConnectError("central offline")
            ids = self.live.send_events(laboratory_id, events)
            if self.fail == "lost-response":
                raise httpx.ReadTimeout("response lost")
            return ids

    transport = LostAck()
    worker = NodeCentralWorker(store, transport)
    worker.tick()
    assert len(worker.state.pending(store.all_events())) == 2
    assert len(store.all_events()) == 2  # central outage did not block agent ingestion
    transport.fail = "lost-response"
    worker = NodeCentralWorker(NodeStore(node_dir), transport)
    worker.tick()
    assert len(central.query_events()) == 2
    assert len(worker.state.pending(store.all_events())) == 2
    transport.fail = False
    central = CentralStore(central_dir)
    client = TestClient(central_app(central_dir, store=central))
    NodeCentralWorker(NodeStore(node_dir), forwarder(node_dir, client)).tick()
    assert len(central.query_events()) == 2
    assert len(worker.state.pending(store.all_events())) == 0
    assert len(store.all_events()) == 2
    assert all(len(agent.events()) == 1 for _, _, _, agent in agents)


def test_status_expiry_restart_and_stale_snapshot(tmp_path: Path) -> None:
    clock = Clock()
    central_dir, admin, central, client, labs = setup(tmp_path, count=1, clock=clock)
    lab_id, node_dir, store, agents = labs[0]
    for _, _, _, agent in agents:
        ingest_agent(node_dir, store, agent)
    worker = NodeCentralWorker(store, forwarder(node_dir, client), monotonic=clock)
    worker.tick()
    device_id = agents[0][1].device_id
    assert central.device(lab_id, device_id)["status"] == "ONLINE"
    stale = worker._snapshot()[0]
    stale["generated_at"] = "2020-01-01T00:00:00Z"
    token = Path(json.loads((node_dir / "config.json").read_text())["central_credential_file"]).read_text().strip()
    response = client.post("/api/v1/nodes/heartbeat", json=stale, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 400
    clock.value = 91
    assert central.lab(lab_id)["node_status"] == "UNREACHABLE"
    device = central.device(lab_id, device_id)
    assert device["status"] == "UNKNOWN" and device["last_known_status"] == "ONLINE"
    restarted = CentralStore(central_dir)
    assert restarted.device(lab_id, device_id)["status"] == "UNKNOWN"
    assert client.get("/api/v1/summary", headers=admin_headers(admin)).json()["unknown"] == 2


def test_auth_cross_lab_malicious_ids_and_request_limits(tmp_path: Path) -> None:
    _, admin, central, client, labs = setup(tmp_path)
    lab_id, node_dir, store, agents = labs[0]
    event = agents[0][3].start()[0]
    config = json.loads((node_dir / "config.json").read_text())
    token = Path(config["central_credential_file"]).read_text().strip()
    headers = {"Authorization": f"Bearer {token}"}
    body = {"schema_version": 1, "laboratory_id": lab_id, "node_id": config["node_id"], "events": [event]}
    assert client.post("/api/v1/nodes/events/batch", json=body).status_code == 401
    assert client.post("/api/v1/nodes/events/batch", json=body, headers={"Authorization": "Bearer bad"}).status_code == 401
    assert client.post("/api/v1/nodes/events/batch", json=dict(body, laboratory_id="LAB-02"), headers=headers).status_code == 401
    invalid = dict(event, laboratory_id="LAB-02")
    response = client.post("/api/v1/nodes/events/batch", json=dict(body, events=[invalid]), headers=headers)
    assert response.status_code == 200 and response.json()["acknowledged_event_ids"] == []
    malicious = dict(event, laboratory_id="../escape", device_id="../escape")
    response = client.post("/api/v1/nodes/events/batch", json=dict(body, events=[malicious]), headers=headers)
    assert response.status_code == 200 and response.json()["rejected"]
    assert client.post("/api/v1/nodes/events/batch", json=dict(body, events=[event] * 101), headers=headers).status_code == 400
    assert client.post("/api/v1/nodes/events/batch", content=b"x" * 1_048_577, headers={**headers, "content-type": "application/json"}).status_code == 413
    assert client.get("/api/v1/events?device_id=../escape", headers=admin_headers(admin)).status_code == 400
    assert central.query_events() == []


def test_out_of_order_renames_queries_pagination_and_exports(tmp_path: Path) -> None:
    _, admin, central, client, labs = setup(tmp_path, count=1)
    lab_id, node_dir, store, agents = labs[0]
    directory, cfg, power, agent = agents[0]
    old = agent.start()[0]
    agent.clock = lambda: "2026-12-19T17:00:00Z"
    shutdown = agent.confirmed_shutdown()
    power.token = "linux:new"
    power.timestamp = "2026-12-20T08:00:00Z"
    new = agent.start()[-1]
    renamed = dict(new, system_hostname="renamed-pc", display_name="Front Row")
    renamed["event_id"] = str(uuid4())
    central.ingest_events(lab_id, [renamed, shutdown, old])
    records = central.query_events()
    assert len(records) == 3
    assert [event["event_type"] for event in records] == ["startup", "shutdown", "startup"]
    assert central.devices[lab_id][cfg.device_id]["system_hostname"] == "renamed-pc"
    headers = admin_headers(admin)
    query = f"/api/v1/events?laboratory_id={lab_id}&device_id={cfg.device_id}&name=Front%20Row&limit=1&offset=0"
    response = client.get(query, headers=headers).json()
    assert response["total"] == 3 and len(response["items"]) == 1
    assert client.get(f"/api/v1/events?event_type=shutdown", headers=headers).json()["total"] == 1
    assert client.get(f"/api/v1/events?power_session_id={power.token}", headers=headers).json()["total"] == 1
    assert client.get("/api/v1/events?from=2026-12-21T00:00:00Z", headers=headers).json()["total"] == 0
    jsonl = client.get("/api/v1/export/jsonl", headers=headers).text
    assert len(jsonl.splitlines()) == 3
    rows = list(csv.DictReader(io.StringIO(client.get("/api/v1/export/csv", headers=headers).text)))
    assert len(rows) == 3 and any(row["event_type"] == "shutdown" for row in rows)


def test_central_interrupted_tail_recovery(tmp_path: Path) -> None:
    central_dir, _, central, _, labs = setup(tmp_path, count=1)
    lab_id, _, _, agents = labs[0]
    event = agents[0][3].start()[0]
    central.ingest_events(lab_id, [event])
    path = next((central_dir / "laboratories" / lab_id / "devices" / event["device_id"] / "events").glob("*.jsonl"))
    with path.open("ab") as stream:
        stream.write(b'{"partial":')
    restarted = CentralStore(central_dir)
    assert len(restarted.query_events()) == 1
    assert list(path.parent.glob("*.incomplete-*"))


def test_concurrent_uploads_from_independent_labs(tmp_path: Path) -> None:
    _, _, central, client, labs = setup(tmp_path)
    for _, node_dir, store, agents in labs:
        for _, _, _, agent in agents:
            ingest_agent(node_dir, store, agent)

    def upload(lab):
        lab_id, node_dir, store, _ = lab
        return forwarder(node_dir, client).send_events(lab_id, store.all_events())

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(upload, labs))
    assert all(len(ids) == 2 for ids in results)
    assert len(central.query_events()) == 4
    assert len(CentralStore(central.directory).query_events()) == 4


def test_paginated_node_snapshot(tmp_path: Path) -> None:
    central_dir, _, central, client, labs = setup(tmp_path, count=1)
    lab_id, node_dir, _, _ = labs[0]
    for number in range(49):
        add_device(node_dir, str(uuid4()), tmp_path / f"extra-token-{number}")
    store = NodeStore(node_dir)
    worker = NodeCentralWorker(store, forwarder(node_dir, client))
    parts = worker._snapshot()
    assert len(parts) == 2 and len(parts[0]["devices"]) == 50
    worker.tick()
    assert central.lab(lab_id)["device_count"] == 51
    assert central.summary()["never_seen"] == 51


def test_omitted_device_in_new_snapshot_becomes_unknown(tmp_path: Path) -> None:
    _, _, central, client, labs = setup(tmp_path, count=1)
    lab_id, node_dir, store, agents = labs[0]
    for _, _, _, agent in agents:
        ingest_agent(node_dir, store, agent)
    sender = forwarder(node_dir, client)
    first = NodeCentralWorker(store, sender)._snapshot()[0]
    sender.send_snapshot(first)
    missing = agents[1][1].device_id
    assert central.device(lab_id, missing)["status"] == "ONLINE"
    second = dict(first, snapshot_id=str(uuid4()), generated_at=utc_string(parse_utc(first["generated_at"]) + timedelta(seconds=1)), devices=[item for item in first["devices"] if item["device_id"] != missing])
    sender.send_snapshot(second)
    assert central.device(lab_id, missing)["status"] == "UNKNOWN"
    assert central.device(lab_id, missing)["last_known_status"] == "ONLINE"


def _server(app, port: int):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.started
    return server, thread


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_real_localhost_two_nodes_four_agents_central_outage(tmp_path: Path) -> None:
    central_dir, admin, _, _, labs = setup(tmp_path)
    central_port = _port()
    node_ports = [_port(), _port()]
    for _, node_dir, _, _ in labs:
        configure_central(node_dir, f"http://127.0.0.1:{central_port}", Path(json.loads((node_dir / "config.json").read_text())["central_credential_file"]))
        from agent.storage.files import atomic_json
        config = json.loads((node_dir / "config.json").read_text())
        config["forward_interval_seconds"] = 1
        config["central_heartbeat_interval_seconds"] = 1
        atomic_json(node_dir / "config.json", config)
    central_server, central_thread = _server(central_app(central_dir), central_port)
    nodes = [_server(node_app(node_dir), port) for (_, node_dir, _, _), port in zip(labs, node_ports)]
    try:
        for (_, _, _, agents), port in zip(labs, node_ports):
            for directory, cfg, power, agent in agents:
                data = cfg.to_dict()
                data["heartbeat_node_url"] = f"http://127.0.0.1:{port}"
                agent.config = Config.from_dict(data)
                agent.start()
                NetworkWorker(directory, agent.config, agent, HTTPTransport(agent.config)).tick()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            result = httpx.get(f"http://127.0.0.1:{central_port}/api/v1/events", headers=admin_headers(admin), timeout=2)
            if result.json()["total"] == 4:
                break
            time.sleep(0.1)
        assert result.json()["total"] == 4
        central_server.should_exit = True
        central_thread.join(timeout=5)
        for _, node_dir, _, agents in labs:
            for _, _, _, agent in agents:
                agent.confirmed_shutdown()
                transport = HTTPTransport(agent.config)
                from agent.sync.state import SyncState
                SyncState(agent.directory / "sync-state.json").synchronize(agent.events(), transport)
        assert all(len(NodeStore(node_dir).all_events()) == 4 for _, node_dir, _, _ in labs)
        central_server, central_thread = _server(central_app(central_dir), central_port)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            result = httpx.get(f"http://127.0.0.1:{central_port}/api/v1/events", headers=admin_headers(admin), timeout=2)
            if result.json()["total"] == 8:
                break
            time.sleep(0.1)
        assert result.json()["total"] == 8
        assert all(len(agent.events()) == 2 for _, _, _, agents in labs for _, _, _, agent in agents)
        assert all(len(NodeStore(node_dir).all_events()) == 4 for _, node_dir, _, _ in labs)
    finally:
        central_server.should_exit = True
        central_thread.join(timeout=5)
        for server, thread in nodes:
            server.should_exit = True
            thread.join(timeout=5)
