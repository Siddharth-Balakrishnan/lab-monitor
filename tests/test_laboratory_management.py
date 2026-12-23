from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from central_server.api import create_app
from central_server.cli import initialize
from central_server.store import CentralStore
from shared.events import new_event, utc_now


class FormFields(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "input" and values.get("name"):
            self.values[values["name"]] = values.get("value", "")


def make_central(tmp_path: Path):
    data = tmp_path / "central"
    admin_file = tmp_path / "admin-token"
    initialize(data, admin_file)
    return data, admin_file.read_text().strip(), CentralStore(data)


def test_lowercase_laboratory_registration_updates_live_store_and_survives_restart(tmp_path: Path):
    data, _, store = make_central(tmp_path)
    node_id = str(uuid4())
    token = store.create_laboratory("rit-virtusa", "RIT Virtusa COE Lab", node_id, 11)
    assert store.authenticate_node("rit-virtusa", node_id, token)
    assert token not in (data / "credentials.json").read_text()
    assert store.lab("rit-virtusa")["expected_device_count"] == 11
    assert store.summary()["laboratories"] == 1
    restarted = CentralStore(data)
    assert restarted.lab("rit-virtusa")["node_status"] == "UNREACHABLE"
    assert restarted.lab("rit-virtusa")["name"] == "RIT Virtusa COE Lab"
    assert restarted.authenticate_node("rit-virtusa", node_id, token)


def test_node_rotation_and_lab_retirement_revoke_auth_but_preserve_event_files(tmp_path: Path):
    data, _, store = make_central(tmp_path)
    lab_id, node_id, device_id = "rit-virtusa", str(uuid4()), str(uuid4())
    old_token = store.create_laboratory(lab_id, "RIT Virtusa COE Lab", node_id, 11)
    event = new_event(device_id=device_id, laboratory_id=lab_id, system_hostname="virtusa-12",
                      display_name=None, operating_system="linux", power_session_id="boot-1",
                      event_type="startup", event_timestamp=utc_now(), timestamp_source="os_boot_time")
    assert store.ingest_events(lab_id, [event])["acknowledged_event_ids"] == [event["event_id"]]
    event_path = data / "laboratories" / lab_id / "devices" / device_id / "events" / f"{event['event_timestamp'][:7]}.jsonl"
    original_bytes = event_path.read_bytes()

    new_token = store.rotate_node_token(lab_id)
    assert not store.authenticate_node(lab_id, node_id, old_token)
    assert store.authenticate_node(lab_id, node_id, new_token)
    store.update_laboratory(lab_id, name="RIT Virtusa COE Lab", expected_device_count=12)
    assert store.lab(lab_id)["expected_device_count"] == 12
    retired = store.retire_laboratory(lab_id)
    assert retired["retired_at"]
    assert store.lab(lab_id)["node_status"] == "RETIRED"
    assert not store.authenticate_node(lab_id, node_id, new_token)
    client = TestClient(create_app(data, store=store))
    rejected = client.post("/api/v1/nodes/events/batch", headers={"Authorization": "Bearer " + new_token},
                           json={"schema_version": 1, "laboratory_id": lab_id, "node_id": node_id, "events": []})
    assert rejected.status_code == 401
    assert event_path.read_bytes() == original_bytes

    restarted = CentralStore(data)
    assert restarted.lab(lab_id)["node_status"] == "RETIRED"
    assert restarted.events[lab_id][device_id] == [event]
    assert not restarted.authenticate_node(lab_id, node_id, new_token)


def test_registration_rejects_duplicate_or_invalid_ids_and_counts(tmp_path: Path):
    _, _, store = make_central(tmp_path)
    node_id = str(uuid4())
    store.create_laboratory("rit-virtusa", "RIT", node_id, 11)
    for lab, node, count in (("../unsafe", str(uuid4()), 1), ("other", node_id, 1),
                             ("other", str(uuid4()), -1), ("other", str(uuid4()), True)):
        try:
            store.create_laboratory(lab, "Other", node, count)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid lab or node registration accepted")


def test_dashboard_management_is_admin_only_csrf_protected_and_token_is_one_time(tmp_path: Path):
    data, admin, store = make_central(tmp_path)
    client = TestClient(create_app(data, store=store))
    assert client.get("/laboratories", follow_redirects=False).status_code == 303
    login_page = client.get("/login")
    fields = FormFields(); fields.feed(login_page.text)
    assert client.post("/login", data={"nonce": fields.values["nonce"], "credential": admin}, follow_redirects=False).status_code == 303

    page = client.get("/laboratories")
    initial_revision = client.get("/dashboard/refresh").json()["catalog_revision"]
    fields = FormFields(); fields.feed(page.text)
    lab_id, node_id = "rit-virtusa", str(uuid4())
    payload = {"csrf": fields.values["csrf"], "laboratory_id": lab_id,
               "name": "RIT Virtusa COE Lab", "node_id": node_id,
               "expected_device_count": "11"}
    denied = client.post("/laboratories/create", data={**payload, "csrf": "wrong"})
    assert denied.status_code == 403
    response = client.post("/laboratories/create", data=payload)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, max-age=0"
    token = response.text.split('id="one-time-node-token"', 1)[1].split(">", 1)[1].split("<", 1)[0]
    assert token and token not in client.get("/laboratories").text
    assert store.authenticate_node(lab_id, node_id, token)
    assert client.get("/dashboard/refresh").json()["catalog_revision"] != initial_revision
    assert "RIT Virtusa COE Lab" in client.get(f"/laboratories/{lab_id}").text


def test_update_and_retirement_dashboard_forms_require_confirmation(tmp_path: Path):
    data, admin, store = make_central(tmp_path)
    lab_id, node_id = "rit-virtusa", str(uuid4())
    store.create_laboratory(lab_id, "RIT Virtusa COE Lab", node_id, 11)
    client = TestClient(create_app(data, store=store))
    page = client.get("/login"); fields = FormFields(); fields.feed(page.text)
    client.post("/login", data={"nonce": fields.values["nonce"], "credential": admin}, follow_redirects=False)
    page = client.get(f"/laboratories/{lab_id}"); fields = FormFields(); fields.feed(page.text)
    assert client.post(f"/laboratories/{lab_id}/update", data={"csrf": fields.values["csrf"], "name": "RIT Virtusa COE Lab", "expected_device_count": "12"}, follow_redirects=False).status_code == 303
    assert store.lab(lab_id)["expected_device_count"] == 12
    assert client.post(f"/laboratories/{lab_id}/retire", data={"csrf": fields.values["csrf"], "confirm": "no"}).status_code == 400
    assert store.lab(lab_id)["node_status"] != "RETIRED"
    assert client.post(f"/laboratories/{lab_id}/retire", data={"csrf": fields.values["csrf"], "confirm": "RETIRE"}, follow_redirects=False).status_code == 303
    assert store.lab(lab_id)["node_status"] == "RETIRED"


def test_dashboard_node_rotation_shows_replacement_once(tmp_path: Path):
    data, admin, store = make_central(tmp_path)
    lab_id, node_id = "rit-virtusa", str(uuid4())
    old_token = store.create_laboratory(lab_id, "RIT Virtusa COE Lab", node_id, 11)
    client = TestClient(create_app(data, store=store))
    page = client.get("/login"); fields = FormFields(); fields.feed(page.text)
    client.post("/login", data={"nonce": fields.values["nonce"], "credential": admin}, follow_redirects=False)
    page = client.get(f"/laboratories/{lab_id}"); fields = FormFields(); fields.feed(page.text)
    response = client.post(f"/laboratories/{lab_id}/node/rotate-token", data={"csrf": fields.values["csrf"], "confirm": "ROTATE"})
    fields = FormFields(); fields.feed(response.text)
    token = response.text.split('id="one-time-node-token"', 1)[1].split(">", 1)[1].split("<", 1)[0]
    assert response.status_code == 200 and token
    assert response.headers["cache-control"] == "no-store, max-age=0"
    assert not store.authenticate_node(lab_id, node_id, old_token)
    assert store.authenticate_node(lab_id, node_id, token)
    assert token not in client.get(f"/laboratories/{lab_id}").text
