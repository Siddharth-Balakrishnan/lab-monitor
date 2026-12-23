from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from central_server.admin_credentials import hash_password, validate_password, verify_password
from central_server.api import create_app
from central_server.cli import add_lab, initialize, initialize_with_password, recover_admin_password
from central_server.store import CentralStore
from heartbeat_node.central import HTTPCentralForwarder, NodeCentralWorker
from heartbeat_node.cli import configure_central, provision
from heartbeat_node.store import NodeStore
from shared.events import new_event

OLD_PASSWORD = "old-administrator-password-value"
NEW_PASSWORD = "new-administrator-password-value"


def legacy(tmp_path: Path):
    data = tmp_path / "central"
    admin_file = tmp_path / "legacy-admin"
    initialize(data, admin_file)
    return data, admin_file.read_text().strip(), CentralStore(data)


def nonce_and_csrf(html: str, name: str) -> str:
    marker = f'name="{name}" value="'
    return html.split(marker, 1)[1].split('"', 1)[0]


def login(client: TestClient, password: str):
    page = client.get("/login")
    nonce = nonce_and_csrf(page.text, "nonce")
    return client.post("/login", data={"nonce": nonce, "credential": password}, follow_redirects=False)


def test_argon2id_password_policy_and_invalid_inputs():
    encoded = hash_password(OLD_PASSWORD)
    assert encoded.startswith("$argon2id$")
    assert verify_password(OLD_PASSWORD, encoded)
    assert not verify_password(NEW_PASSWORD, encoded)
    for password in ("", "short", " " * 12, "x" * 1025):
        with pytest.raises(ValueError):
            validate_password(password)
    assert not verify_password("x" * 100_000, encoded)


def test_legacy_admin_token_migrates_atomically_to_password_hash(tmp_path: Path):
    data, token, store = legacy(tmp_path)
    assert store.authenticate_admin(token)
    saved = json.loads((data / "credentials.json").read_text())
    assert "admin_hash" not in saved
    assert saved["admin_password_hash"].startswith("$argon2id$")
    assert store.authenticate_admin(token)
    assert not store.authenticate_admin("")
    assert not store.authenticate_admin("x" * 1025)


def test_interrupted_password_change_keeps_previous_credential(tmp_path: Path, monkeypatch):
    data = tmp_path / "central"
    initialize_with_password(data, OLD_PASSWORD)
    store = CentralStore(data)
    before = (data / "credentials.json").read_bytes()
    import central_server.store as store_module
    original = store_module.atomic_json

    def fail_credentials(path, value):
        if path.name == "credentials.json":
            raise OSError("simulated disk full")
        return original(path, value)

    monkeypatch.setattr(store_module, "atomic_json", fail_credentials)
    with pytest.raises(OSError):
        store.change_admin_password(OLD_PASSWORD, NEW_PASSWORD)
    assert (data / "credentials.json").read_bytes() == before
    monkeypatch.setattr(store_module, "atomic_json", original)
    assert store.authenticate_admin(OLD_PASSWORD)
    assert not store.authenticate_admin(NEW_PASSWORD)


def test_dashboard_password_change_revokes_other_sessions_and_rotates_current_session(tmp_path: Path):
    data = tmp_path / "central"
    initialize_with_password(data, OLD_PASSWORD)
    store = CentralStore(data)
    app = create_app(data, store=store)
    first, second = TestClient(app), TestClient(app)
    assert login(first, OLD_PASSWORD).status_code == 303
    first_session = first.cookies["lab_monitor_session"]
    assert login(second, OLD_PASSWORD).status_code == 303
    second_session = second.cookies["lab_monitor_session"]
    assert first_session != second_session
    page = first.get("/settings")
    csrf = nonce_and_csrf(page.text, "csrf")
    changed = first.post("/settings/password", data={"csrf": csrf, "current_password": OLD_PASSWORD,
        "new_password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD}, follow_redirects=False)
    assert changed.status_code == 303
    assert first.cookies["lab_monitor_session"] != first_session
    assert first.get("/settings").status_code == 200
    assert second.get("/settings", follow_redirects=False).status_code == 303
    assert store.authenticate_admin(NEW_PASSWORD)
    assert not store.authenticate_admin(OLD_PASSWORD)


def test_recovery_cli_preserves_node_credentials_and_laboratory_files(tmp_path: Path):
    data, _, store = legacy(tmp_path)
    node_id, lab = str(uuid4()), "rit-virtusa"
    add_lab(data, lab, "RIT Virtusa COE Lab", node_id, tmp_path / "node-token")
    # Keep an opaque historical JSONL file and verify recovery only changes credentials.json.
    record_path = data / "laboratories" / lab / "devices" / str(uuid4()) / "events" / "2026-12.jsonl"
    record_path.parent.mkdir(parents=True)
    event_device_id = record_path.parent.parent.name
    record = new_event(device_id=event_device_id, laboratory_id=lab, system_hostname="fixture-pc",
        display_name=None, operating_system="linux", power_session_id="fixture-boot",
        event_type="startup", event_timestamp="2026-12-22T08:00:00Z", timestamp_source="os_boot_time")
    record_path.write_text(json.dumps(record) + "\n")
    history_before = record_path.read_bytes()
    credentials_before = json.loads((data / "credentials.json").read_text())["nodes"]
    recover_admin_password(data, NEW_PASSWORD)
    recovered = CentralStore(data)
    assert recovered.authenticate_admin(NEW_PASSWORD)
    assert not recovered.authenticate_admin((tmp_path / "legacy-admin").read_text().strip())
    assert json.loads((data / "credentials.json").read_text())["nodes"] == credentials_before
    assert record_path.read_bytes() == history_before


def test_dashboard_settings_require_admin_and_csrf_and_set_secure_cookie(tmp_path: Path):
    data = tmp_path / "central"
    initialize_with_password(data, OLD_PASSWORD)
    store = CentralStore(data)
    client = TestClient(create_app(data, store=store))
    assert client.get("/settings", follow_redirects=False).status_code == 303
    login(client, OLD_PASSWORD)
    page = client.get("/settings")
    assert "Administrator account" in page.text and "NETWORK &amp; DOMAINS" in page.text
    payload = {"csrf": "bad", "admin_url": "https://admin.example", "ingest_url": "", "distribution_url": ""}
    assert client.post("/settings/network", data=payload).status_code == 403
    payload["csrf"] = nonce_and_csrf(page.text, "csrf")
    payload["secure_cookies"] = "false"
    assert client.post("/settings/network", data=payload, follow_redirects=False).status_code == 303
    assert store.network_settings()["secure_cookies"] is True  # HTTPS origin overrides a false development flag.
    fresh_client = TestClient(create_app(data, store=store))
    login_response = fresh_client.get("/login")
    cookie = login_response.headers["set-cookie"]
    assert "lab_monitor_login=" in cookie
    assert "; Secure" in cookie


def test_loopback_http_can_use_nonsecure_cookie_only_in_explicit_development_mode(tmp_path: Path):
    data, _, store = legacy(tmp_path)
    store.update_network_settings({"admin_url": "http://127.0.0.1:8100", "ingest_url": "", "distribution_url": ""}, secure_cookies=False)
    response = TestClient(create_app(data, store=store)).get("/login")
    assert "lab_monitor_login=" in response.headers["set-cookie"]
    assert "; Secure" not in response.headers["set-cookie"]


def test_corrupted_administrator_credential_state_requires_recovery_without_blocking_recovery(tmp_path: Path):
    data, _, _ = legacy(tmp_path)
    credentials_path = data / "credentials.json"
    credentials = json.loads(credentials_path.read_text())
    credentials.pop("admin_hash")
    credentials_path.write_text(json.dumps(credentials))
    with pytest.raises(ValueError, match="recovery CLI"):
        CentralStore(data)
    recover_admin_password(data, NEW_PASSWORD)
    assert CentralStore(data).authenticate_admin(NEW_PASSWORD)


@pytest.mark.parametrize("bad", [
    "http://example.edu", "https://user:password@example.edu", "https://example.edu/path",
    "https://example.edu?next=x", "https://example.edu#fragment", "https://bad host.edu",
    "javascript:alert(1)", "https://169.254.169.254", "https://0.0.0.0", "https://[ff02::1]",
])
def test_domain_validation_rejects_malformed_or_unsafe_origins(bad: str, tmp_path: Path):
    data, _, store = legacy(tmp_path)
    with pytest.raises(ValueError):
        store.update_network_settings({"admin_url": bad, "ingest_url": "", "distribution_url": ""}, secure_cookies=False)
    assert "network_domains" not in json.loads((data / "config.json").read_text())


def test_domain_duplicates_and_loopback_http_policy(tmp_path: Path):
    _, _, store = legacy(tmp_path)
    with pytest.raises(ValueError, match="unique"):
        store.update_network_settings({"admin_url": "https://EXAMPLE.edu", "ingest_url": "https://example.edu:443/", "distribution_url": ""}, secure_cookies=True)
    saved = store.update_network_settings({"admin_url": "http://127.0.0.1:8100", "ingest_url": "", "distribution_url": ""}, secure_cookies=False)
    assert saved["domains"]["admin_url"] == "http://127.0.0.1:8100"
    assert store.update_network_settings({"admin_url": "https://172.20.4.8", "ingest_url": "", "distribution_url": ""}, secure_cookies=True)["domains"]["admin_url"] == "https://172.20.4.8"


def test_network_settings_migration_persists_partial_ack_and_rollback(tmp_path: Path):
    data, _, store = legacy(tmp_path)
    first_node, second_node = str(uuid4()), str(uuid4())
    old_domain = {"admin_url": "https://admin.example", "ingest_url": "https://old-ingest.example", "distribution_url": "https://downloads.example"}
    store.update_network_settings(old_domain, secure_cookies=True)
    first_token = store.create_laboratory("lab-one", "Lab One", first_node, 3)
    second_token = store.create_laboratory("lab-two", "Lab Two", second_node, 4)
    target = {**old_domain, "ingest_url": "https://new-ingest.example"}
    result = store.update_network_settings(target, secure_cookies=True)
    migration = result["migration"]
    assert migration["state"] == "staged"
    assert store.node_migration("lab-one", first_node)["action"] == "prepare"
    assert store.acknowledge_node_migration("lab-one", first_node, migration["migration_id"], "prepared")["migration"]["nodes"]["lab-one"]["state"] == "prepared"
    restarted = CentralStore(data)
    assert restarted.network_settings()["migration"]["nodes"]["lab-one"]["state"] == "prepared"
    restarted.activate_ingest_migration()
    assert restarted.node_migration("lab-one", first_node)["action"] == "switch"
    assert restarted.node_migration("lab-two", second_node)["action"] == "prepare"
    restarted.acknowledge_node_migration("lab-one", first_node, migration["migration_id"], "switched", "https://new-ingest.example")
    assert restarted.network_settings()["migration"]["state"] == "committing"  # second node is offline/pending
    restarted.acknowledge_node_migration("lab-two", second_node, migration["migration_id"], "prepared")
    restarted.acknowledge_node_migration("lab-two", second_node, migration["migration_id"], "switched", "https://new-ingest.example")
    assert restarted.network_settings()["migration"]["state"] == "complete"
    rolled = restarted.rollback_ingest_migration()
    assert rolled["domains"]["ingest_url"] == "https://old-ingest.example"
    assert restarted.node_migration("lab-one", first_node)["action"] == "rollback"
    restarted.acknowledge_node_migration("lab-one", first_node, migration["migration_id"], "rolled_back")
    restarted.acknowledge_node_migration("lab-two", second_node, migration["migration_id"], "rolled_back")
    assert restarted.network_settings()["migration"]["state"] == "rolled_back"
    assert not restarted.authenticate_node("lab-one", first_node, "wrong")
    assert first_token and second_token


def test_migration_ack_is_node_and_lab_scoped_and_cannot_claim_wrong_target(tmp_path: Path):
    _, _, store = legacy(tmp_path)
    node_id = str(uuid4())
    store.update_network_settings({"admin_url": "", "ingest_url": "https://old.example", "distribution_url": ""}, secure_cookies=False)
    store.create_laboratory("lab-one", "Lab One", node_id, 1)
    migration = store.update_network_settings({"admin_url": "", "ingest_url": "https://new.example", "distribution_url": ""}, secure_cookies=False)["migration"]
    with pytest.raises(ValueError):
        store.acknowledge_node_migration("lab-one", str(uuid4()), migration["migration_id"], "prepared")
    store.activate_ingest_migration()
    store.acknowledge_node_migration("lab-one", node_id, migration["migration_id"], "prepared")
    with pytest.raises(ValueError):
        store.acknowledge_node_migration("lab-one", node_id, migration["migration_id"], "switched", "https://wrong.example")


def test_retired_node_is_terminal_during_migration_and_history_survives(tmp_path: Path):
    data, _, store = legacy(tmp_path)
    first, second = str(uuid4()), str(uuid4())
    store.update_network_settings({"admin_url": "", "ingest_url": "https://old.example", "distribution_url": ""}, secure_cookies=False)
    store.create_laboratory("lab-one", "Lab One", first, 1)
    store.create_laboratory("lab-two", "Lab Two", second, 1)
    target = {"admin_url": "", "ingest_url": "https://new.example", "distribution_url": ""}
    store.update_network_settings(target, secure_cookies=False)
    store.retire_laboratory("lab-two")
    restarted = CentralStore(data)
    assert restarted.network_settings()["migration"]["nodes"]["lab-two"]["state"] == "retired"
    restarted.activate_ingest_migration()
    restarted.acknowledge_node_migration("lab-one", first, restarted.network_settings()["migration"]["migration_id"], "prepared")
    restarted.acknowledge_node_migration("lab-one", first, restarted.network_settings()["migration"]["migration_id"], "switched", "https://new.example")
    assert restarted.network_settings()["migration"]["state"] == "complete"
    assert restarted.labs["lab-two"]["retired_at"]


def test_node_worker_waits_for_target_then_switches_without_reinstall_and_rolls_back(tmp_path: Path):
    data, _, central = legacy(tmp_path)
    node_dir, node_admin = tmp_path / "node", tmp_path / "node-admin"
    provision(node_dir, "rit-virtusa", node_admin)
    node_config = json.loads((node_dir / "config.json").read_text())
    node_id = node_config["node_id"]
    old_url = "https://old-ingest.example"
    central.update_network_settings({"admin_url": "", "ingest_url": old_url, "distribution_url": ""}, secure_cookies=False)
    token = central.create_laboratory("rit-virtusa", "RIT Virtusa COE Lab", node_id, 11)
    node_credential = tmp_path / "central-node-credential"
    node_credential.write_text(token)
    configure_central(node_dir, old_url, node_credential)
    node = NodeStore(node_dir)

    class FakeForwarder:
        def __init__(self):
            self.url = old_url
            self.reachable = False

        def migration(self, lab_id):
            return central.node_migration(lab_id, node_id)

        def verify_migration_target(self, target, lab_id, migration_id):
            if not self.reachable:
                raise httpx.ConnectError("development fixture endpoint unreachable")
            assert target == "https://new-ingest.example"

        def acknowledge_migration(self, lab_id, migration_id, state, *, active_url=None):
            central.acknowledge_node_migration(lab_id, node_id, migration_id, state, active_url)

        def send_snapshot(self, body):
            return None

        def send_events(self, lab_id, events):
            return [event["event_id"] for event in events]

    forwarder = FakeForwarder()
    worker = NodeCentralWorker(node, forwarder)
    target = "https://new-ingest.example"
    migration = central.update_network_settings({"admin_url": "", "ingest_url": target, "distribution_url": ""}, secure_cookies=False)["migration"]
    worker.tick()
    assert node.config["central_url"] == old_url
    assert central.node_migration("rit-virtusa", node_id)["state"] == "pending"
    forwarder.reachable = True
    worker.next_migration = 0
    worker.tick()
    assert central.node_migration("rit-virtusa", node_id)["state"] == "prepared"
    central.activate_ingest_migration()
    worker.next_migration = 0
    worker.tick()
    assert node.config["central_url"] == target
    assert central.network_settings()["migration"]["state"] == "complete"
    central.rollback_ingest_migration()
    worker.next_migration = 0
    worker.tick()
    assert node.config["central_url"] == old_url
    assert central.network_settings()["migration"]["state"] == "rolled_back"
    assert json.loads((node_dir / "forwarding-state" / "domain-migration.json").read_text())["migration_id"] == migration["migration_id"]


def test_httpx_ingress_probe_does_not_follow_redirects_or_leak_credentials(tmp_path: Path):
    token_path = tmp_path / "node-central-token"
    token_path.write_text("fixture-secret")
    requests = []

    def redirect(request):
        requests.append(request)
        return httpx.Response(302, headers={"Location": "https://attacker.example/collect"})

    client = httpx.Client(transport=httpx.MockTransport(redirect))
    forwarder = HTTPCentralForwarder("https://old.example", token_path, str(uuid4()), client=client)
    with pytest.raises(httpx.HTTPStatusError):
        forwarder.verify_migration_target("https://new.example", "rit-virtusa", "migration-id")
    assert len(requests) == 1
    assert requests[0].url.host == "new.example"
    assert "fixture-secret" not in str(requests[0].url)
    client.close()
