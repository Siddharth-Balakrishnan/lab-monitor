"""Node-local dashboard and offline access checks; isolated temporary files only."""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from agent.storage.files import atomic_json, read_json
from heartbeat_node.api import create_app
from heartbeat_node.dashboard import set_dashboard_password
from heartbeat_node.dashboard_data import detail, diagnostics, overview
from heartbeat_node.forwarding import ForwardingState
from shared.events import new_event
from tests.test_phase2 import setup_node
from tests.test_device_enrollment import _renewal_fixture


def login(client: TestClient, password: str = "PrivateNodePassword123!") -> None:
    page = client.get("/login")
    assert page.status_code == 200
    nonce = re.search(r'name="nonce" value="([^"]+)"', page.text).group(1)
    response = client.post("/login", data={"nonce": nonce, "password": password}, follow_redirects=False)
    assert response.status_code == 303


def test_node_dashboard_is_private_offline_and_exports_original_events(tmp_path: Path) -> None:
    node_dir, _, store, _, agents = setup_node(tmp_path)
    set_dashboard_password(node_dir, "PrivateNodePassword123!")
    app = create_app(node_dir, store=store)
    client = TestClient(app.state.dashboard_app)
    for path in ("/", "/computers", "/events", "/diagnostics", "/refresh", "/export/jsonl"):
        assert client.get(path).status_code == 401
    assert "Central administrator" in client.get("/login").text or "central administrator" in client.get("/login").text
    login(client)
    directory, config, power, agent = agents[0]
    startup = agent.start()[0]
    store.ingest_events(config.device_id, [startup])
    home = client.get("/")
    assert home.status_code == 200 and config.device_id in home.text
    assert "1" in home.text and "Local heartbeat node" in home.text
    computer = client.get(f"/computers/{config.device_id}")
    assert computer.status_code == 200 and "Power event timeline" in computer.text
    assert "Unknown time" in computer.text and "Known time only" in computer.text
    events = client.get("/events?event_type=startup")
    assert events.status_code == 200 and "PENDING" in events.text
    exported = client.get("/export/jsonl")
    assert exported.status_code == 200 and startup["event_id"] in exported.text
    assert "forwarding_state" not in exported.text  # raw JSONL unchanged
    ForwardingState(node_dir / "forwarding-state" / "state.json").acknowledge([startup], [startup["event_id"]])
    assert "FORWARDED" in client.get("/events").text
    assert startup["event_id"] in client.get("/export/csv").text
    assert len(store.device_events(config.device_id)) == 1


def test_node_password_rotation_revokes_sessions_and_login_is_throttled(tmp_path: Path) -> None:
    node_dir, _, store, _, _ = setup_node(tmp_path)
    set_dashboard_password(node_dir, "PrivateNodePassword123!")
    client = TestClient(create_app(node_dir, store=store).state.dashboard_app)
    login(client)
    assert client.get("/").status_code == 200
    set_dashboard_password(node_dir, "AnotherPrivateNodePass123!")
    assert client.get("/").status_code == 401
    for _ in range(5):
        page = client.get("/login")
        nonce = re.search(r'name="nonce" value="([^"]+)"', page.text).group(1)
        assert client.post("/login", data={"nonce": nonce, "password": "wrong"}).status_code == 401
    page = client.get("/login")
    nonce = re.search(r'name="nonce" value="([^"]+)"', page.text).group(1)
    assert client.post("/login", data={"nonce": nonce, "password": "AnotherPrivateNodePass123!"}).status_code == 401
    assert "AnotherPrivateNodePass123!" not in (node_dir / "dashboard-auth.json").read_text()
    assert (node_dir / "dashboard-auth.json").stat().st_mode & 0o077 == 0


def test_lan_route_only_with_node_tls_and_loopback_port_is_not_lan_bound(tmp_path: Path) -> None:
    node_dir, _, store, _, _ = setup_node(tmp_path)
    set_dashboard_password(node_dir, "PrivateNodePassword123!")
    app = create_app(node_dir, store=store)
    assert TestClient(app).get("/dashboard/login").status_code == 404
    config = read_json(node_dir / "config.json")
    config.update(tls_cert_file=str(node_dir / "cert.pem"), tls_key_file=str(node_dir / "key.pem"))
    atomic_json(node_dir / "config.json", config)
    tls_app = create_app(node_dir)
    client = TestClient(tls_app, base_url="https://node.example")
    assert client.get("/dashboard/login").status_code == 200
    assert client.get("/dashboard/assets/dashboard.css").status_code == 200
    assert "Secure" in client.get("/dashboard/login").headers["set-cookie"]
    assert client.cookies.get("lab_monitor_node_login")
    assert "host=\"127.0.0.1\"" in Path("heartbeat_node/cli.py").read_text()


def test_node_data_duration_filter_and_diagnostics_are_local(tmp_path: Path) -> None:
    node_dir, _, store, _, agents = setup_node(tmp_path)
    _, cfg, _, agent = agents[0]
    startup = new_event(device_id=cfg.device_id, laboratory_id=cfg.laboratory_id,
                        system_hostname="pc-0", display_name=None, operating_system="linux",
                        power_session_id="boot-a", event_type="startup", event_timestamp="2026-12-20T01:00:00Z",
                        timestamp_source="os_boot_time")
    shutdown = new_event(device_id=cfg.device_id, laboratory_id=cfg.laboratory_id,
                         system_hostname="pc-0", display_name=None, operating_system="linux",
                         power_session_id="boot-a", event_type="shutdown", event_timestamp="2026-12-20T03:00:00Z",
                         timestamp_source="os_shutdown_notification")
    metadata = read_json(node_dir / "devices" / cfg.device_id / "device.json")
    metadata["onboarded_at"] = "2026-12-20T00:00:00Z"
    atomic_json(node_dir / "devices" / cfg.device_id / "device.json", metadata)
    store.devices[cfg.device_id]["onboarded_at"] = metadata["onboarded_at"]
    store.ingest_events(cfg.device_id, [shutdown, startup, startup])
    result = detail(store, cfg.device_id, now="2026-12-20T05:00:00Z")
    assert result["durations"]["on_seconds"] == 7200
    assert result["durations"]["off_seconds"] == 0
    assert result["durations"]["unknown_seconds"] == 10800
    assert overview(store)["pending"] == 2
    assert diagnostics(store)["central_state"] == "NOT CONFIGURED"
    set_dashboard_password(node_dir, "PrivateNodePassword123!")
    client = TestClient(create_app(node_dir, store=store).state.dashboard_app)
    login(client)
    assert startup["event_id"] in client.get("/export/jsonl?from=20/12/2026&to=21/12/2026").text
    assert client.get("/export/jsonl?from=21/12/2026&to=22/12/2026").text == ""
    assert client.get("/export/csv?event_type=shutdown").status_code == 200
    assert client.get("/events?event_type=bogus").status_code == 400


def test_dashboard_escapes_untrusted_names_and_rejects_logout_without_csrf(tmp_path: Path) -> None:
    node_dir, _, store, _, agents = setup_node(tmp_path)
    _, cfg, _, _ = agents[0]
    store.devices[cfg.device_id]["display_name"] = '<script>alert("x")</script>'
    set_dashboard_password(node_dir, "PrivateNodePassword123!")
    client = TestClient(create_app(node_dir, store=store).state.dashboard_app)
    login(client)
    page = client.get("/computers")
    assert "&lt;script&gt;" in page.text and '<script>alert("x")</script>' not in page.text
    assert client.post("/logout", data={"csrf": "wrong"}).status_code == 403
    assert client.get("/").status_code == 200


def test_certificate_diagnostics_expire_without_changing_local_history(tmp_path: Path) -> None:
    node_dir, _, store, _, agents = setup_node(tmp_path)
    _, cfg, _, _ = agents[0]
    event = new_event(device_id=cfg.device_id, laboratory_id=cfg.laboratory_id,
                      system_hostname="demo", display_name=None, operating_system="linux",
                      power_session_id="boot", event_type="startup",
                      event_timestamp="2026-12-20T01:00:00Z", timestamp_source="os_boot_time")
    store.ingest_events(cfg.device_id, [event])
    now, cert_path = _renewal_fixture(tmp_path / "certificate-fixture", timedelta(days=7))
    store.config["tls_cert_file"] = str(cert_path)
    assert diagnostics(store, now=now)["certificate_state"] == "VALID"
    expired = diagnostics(store, now=now + timedelta(days=8))
    assert expired["certificate_state"] == "EXPIRED"
    assert expired["pending"] == 1
    assert store.device_events(cfg.device_id) == [event]
