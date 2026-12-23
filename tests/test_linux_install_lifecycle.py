from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest

from agent.core.config import initialize_config
from agent.core.session import AgentSession
from installer.core import install, make_plan, uninstall
from scripts.verify_pilot_tiers import index_events, matching


def make_existing_install(tmp_path: Path) -> tuple[Path, Path, Path]:
    data = tmp_path / "data"
    data.mkdir()
    credential = data / "credential"
    credential.write_text("credential-material-placeholder\n")
    config = initialize_config(
        data,
        laboratory_id="LAB-LINUX",
        heartbeat_node_url="http://127.0.0.1:8201",
        credential_file=str(credential),
        display_name="Existing display name",
        hostname="existing-host",
        device_id="11111111-2222-4333-8444-555555555555",
    )
    # The bytes are intentionally private test fixtures and are never printed.
    for name, content in (
        ("events.jsonl", b'{"event_id":"retained-event"}\n'),
        ("sync-state.json", b'{"acknowledged_event_ids":["retained-event"]}\n'),
        ("session-state.json", b'{"power_session_id":"linux:test-boot"}\n'),
    ):
        (data / name).write_bytes(content)
    bundle = tmp_path / "bundle"
    (bundle / "wheelhouse").mkdir(parents=True)
    (bundle / "release-info.json").write_text(json.dumps({"version": "0.6.2", "platform": "linux-x64"}))
    return data, bundle, credential


def test_upgrade_plan_keeps_existing_identity_config_and_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data, bundle, credential = make_existing_install(tmp_path)
    monkeypatch.setattr("installer.core.socket.gethostname", lambda: "existing-host")
    before = {path.name: path.read_bytes() for path in data.iterdir() if path.is_file()}
    replacement_credential = tmp_path / "different-credential"
    replacement_credential.write_text("must-not-replace-existing-credential\n")

    plan = make_plan(
        bundle,
        lab="LAB-LINUX",
        url="http://127.0.0.1:8201",
        credential=replacement_credential,
        name="A new display name must not replace the old one",
        device_id=str(uuid4()),
        directory=data,
        system="Linux",
    )
    install(plan, unattended=True, dry_run=True)
    uninstall(bundle, dry_run=True)

    after = {path.name: path.read_bytes() for path in data.iterdir() if path.is_file()}
    assert plan.upgrade is True
    assert plan.version == "0.6.2"
    assert plan.device_id == "11111111-2222-4333-8444-555555555555"
    assert plan.display_name == "Existing display name"
    assert plan.system_hostname == "existing-host"
    assert plan.laboratory_id == "LAB-LINUX"
    assert plan.heartbeat_node_url == "http://127.0.0.1:8201"
    assert plan.credential_file == credential
    assert after == before


@pytest.mark.parametrize(
    ("lab", "url"),
    [("LAB-OTHER", "http://127.0.0.1:8201"), ("LAB-LINUX", "https://other-node.example")],
)
def test_upgrade_refuses_laboratory_or_node_changes(tmp_path: Path, lab: str, url: str):
    data, bundle, credential = make_existing_install(tmp_path)
    with pytest.raises(ValueError):
        make_plan(bundle, lab=lab, url=url, credential=credential, directory=data, system="Linux")


def test_linux_uninstaller_removes_application_but_never_data_directory():
    script = (Path(__file__).resolve().parents[1] / "installers/linux/uninstall.sh").read_text()
    assert "rm -rf /opt/lab-monitor" in script
    assert "rm -rf /var/lib/lab-monitor" not in script
    assert "historical records were preserved" in script


def test_pilot_tier_comparison_matches_stable_ids_timestamps_and_sessions():
    one = {"event_id": "event-one", "event_timestamp": "2026-12-22T03:04:05Z", "power_session_id": "linux:boot-one"}
    another = dict(one)
    left = index_events([one])
    right = index_events([another])
    assert matching(left, right)
    changed_session = dict(one, power_session_id="linux:boot-two")
    assert not matching(left, index_events([changed_session]))
    with pytest.raises(ValueError, match="duplicate"):
        index_events([one, another])


def test_config_reinitialization_for_reinstall_does_not_add_same_boot_startup(tmp_path: Path):
    class Boot:
        def boot_id(self) -> str:
            return "linux:stable-boot"

        def boot_timestamp(self) -> str:
            return "2026-12-22T03:04:05Z"

    from agent.storage.files import read_jsonl

    config = initialize_config(
        tmp_path,
        laboratory_id="LAB-LINUX",
        heartbeat_node_url="http://127.0.0.1:8201",
        credential_file=str(tmp_path / "credential"),
        hostname="pilot-host",
    )
    AgentSession(tmp_path, config, Boot(), clock=lambda: "2026-12-22T03:05:00Z").start()
    initialize_config(
        tmp_path,
        laboratory_id="LAB-LINUX",
        heartbeat_node_url="http://127.0.0.1:8201",
        credential_file=str(tmp_path / "credential"),
        hostname="pilot-host",
    )
    assert AgentSession(tmp_path, config, Boot(), clock=lambda: "2026-12-22T03:06:00Z").start() == []
    events = read_jsonl(tmp_path / "events.jsonl")
    assert [event["event_type"] for event in events] == ["startup"]
