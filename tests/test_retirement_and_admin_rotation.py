from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest

from central_server.cli import add_lab, initialize, rotate_admin_token
from central_server.store import CentralStore
from heartbeat_node.cli import add_device, provision, retire_device
from heartbeat_node.store import NodeStore
from shared.events import new_event


def test_lowercase_lab_id_is_safely_stored(tmp_path: Path):
    data = tmp_path / "central"
    initialize(data, tmp_path / "admin")
    lab = "rit-virtusa"
    add_lab(data, lab, "RIT Virtusa COE Lab", str(uuid4()), tmp_path / "node-token")
    assert (data / "laboratories" / lab / "laboratory.json").is_file()
    with pytest.raises(ValueError):
        add_lab(data, "../bad", "Invalid", str(uuid4()), tmp_path / "bad-token")


def test_device_onboarding_timestamp_is_durable_and_legacy_history_has_boundary(tmp_path: Path):
    data = tmp_path / "central"
    initialize(data, tmp_path / "admin")
    add_lab(data, "rit-virtusa", "RIT Virtusa COE Lab", str(uuid4()), tmp_path / "node-token")
    store = CentralStore(data)
    device = str(uuid4())
    event = new_event(device_id=device, laboratory_id="rit-virtusa", system_hostname="rit-pc", display_name=None,
                      operating_system="linux", power_session_id="boot-1", event_type="startup",
                      event_timestamp="2026-12-22T00:00:00Z", timestamp_source="os_boot_time")
    received = store.now()
    store.ingest_events("rit-virtusa", [event])
    metadata_path = data / "laboratories" / "rit-virtusa" / "devices" / device / "device.json"
    metadata = json.loads(metadata_path.read_text())
    assert metadata["onboarded_at"] == received
    assert metadata["onboarding_source"] == "central_first_observation"

    metadata.pop("onboarded_at")
    metadata.pop("onboarding_source")
    metadata_path.write_text(json.dumps(metadata))
    reopened = CentralStore(data)
    recovered = reopened.devices["rit-virtusa"][device]
    assert recovered["onboarded_at"] == event["event_timestamp"]
    assert recovered["onboarding_source"] == "legacy_first_event"


def test_single_admin_token_rotation_invalidates_old_token(tmp_path: Path):
    data = tmp_path / "central"
    old_file, new_file = tmp_path / "admin-old", tmp_path / "admin-new"
    initialize(data, old_file)
    old_token = old_file.read_text().strip()
    rotate_admin_token(data, new_file)
    new_token = new_file.read_text().strip()
    store = CentralStore(data)
    assert old_token != new_token
    assert not store.authenticate_admin(old_token)
    assert store.authenticate_admin(new_token)
    assert new_file.stat().st_mode & 0o077 == 0


def test_retiring_node_device_revokes_auth_but_preserves_jsonl(tmp_path: Path):
    data = tmp_path / "node"
    admin_file = tmp_path / "node-admin"
    provision(data, "rit-virtusa", admin_file)
    device_id = str(uuid4())
    token_file = tmp_path / "device-token"
    add_device(data, device_id, token_file)
    event = new_event(device_id=device_id, laboratory_id="rit-virtusa", system_hostname="rit-pc",
                      display_name=None, operating_system="linux", power_session_id="boot-1",
                      event_type="startup", event_timestamp="2026-12-23T00:00:00Z", timestamp_source="os_boot_time")
    assert NodeStore(data).ingest_events(device_id, [event])["acknowledged_event_ids"] == [event["event_id"]]
    event_path = data / "devices" / device_id / "events" / "2026-12.jsonl"
    before = event_path.read_bytes()
    retire_device(data, device_id)
    assert event_path.read_bytes() == before
    assert json.loads((data / "credentials.json").read_text())["devices"] == {}
    assert json.loads((data / "devices" / device_id / "device.json").read_text())["retired_at"]
    reopened = NodeStore(data)
    assert device_id not in reopened.devices
    assert event_path.exists()
