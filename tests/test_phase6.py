"""Portable macOS adapter checks; native transitions require Intel hardware."""
from __future__ import annotations

import plistlib
import platform
import os
from pathlib import Path
from uuid import uuid4

import pytest

from agent.core.config import initialize_config
from agent.core.session import AgentSession
from agent.platforms.macos.boot import MacOSPowerSession
from agent.storage.files import read_jsonl
from installer.core import compatibility, paths
from installer.cli import workflow

ROOT = Path(__file__).resolve().parents[1]


def test_mac_boot_identity_and_timestamp():
    boot = str(uuid4())
    power = MacOSPowerSession(sysctl=lambda key: boot, boot_time=lambda: 1760000000)
    assert power.boot_id() == f"macos:{boot}"
    assert power.boot_timestamp().endswith("Z")
    with pytest.raises(RuntimeError):
        MacOSPowerSession(sysctl=lambda key: "invalid").boot_id()


def test_mac_service_restart_and_unconfirmed_next_boot(tmp_path: Path):
    config = initialize_config(tmp_path, laboratory_id="LAB-01", heartbeat_node_url="https://node.example.invalid", credential_file=str(tmp_path / "credential"))
    first = str(uuid4())
    power = MacOSPowerSession(sysctl=lambda key: first, boot_time=lambda: 1760000000)
    session = AgentSession(tmp_path, config, power)
    assert [e["event_type"] for e in session.start()] == ["startup"]
    session.checkpoint()
    assert AgentSession(tmp_path, config, power).start() == []
    assert [e["event_type"] for e in read_jsonl(tmp_path / "events.jsonl")] == ["startup"]
    second = str(uuid4())
    recovered = AgentSession(tmp_path, config, MacOSPowerSession(sysctl=lambda key: second, boot_time=lambda: 1760001000)).start()
    assert [e["event_type"] for e in recovered] == ["startup"]
    # Without reliable shutdown evidence, the prior session remains open.
    assert all(e["operating_system"] == "macos" for e in recovered)


def test_mac_installer_and_paths():
    assert compatibility(system="Darwin", machine="x86_64", python_version=(3, 12), service_manager=True)[0].status == "PASS"
    assert compatibility(system="Darwin", machine="arm64", python_version=(3, 12), service_manager=True)[1].status == "FAIL"
    assert paths("Darwin")[0] == Path("/Library/Application Support/LabMonitor")
    plist = plistlib.loads((ROOT / "installers/macos/edu.rit.labmonitor.agent.plist").read_bytes())
    assert plist["Label"] == "edu.rit.labmonitor.agent"
    assert plist["RunAtLoad"] and plist["KeepAlive"]
    assert plist["UserName"] == "_labmonitor"
    assert os.access(ROOT / "installers/macos/install.sh", os.X_OK)
    assert os.access(ROOT / "installers/macos/uninstall.sh", os.X_OK)


def test_native_build_is_gated_on_intel_macos(tmp_path: Path):
    if platform.system() == "Darwin" and platform.machine() == "x86_64":
        pytest.skip("Native build is intentionally exercised by the separate release gate")
    from scripts.build_macos_release import build
    with pytest.raises(RuntimeError, match="native Intel macOS"):
        build("0.6.0", tmp_path)


def test_wrong_platform_bundle_rejected_before_changes(tmp_path: Path, monkeypatch):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "release-info.json").write_text('{"version":"0.6.0","platform":"macos-intel"}')
    monkeypatch.setattr("installer.cli.platform.system", lambda: "Linux")
    assert workflow(bundle, unattended=True, dry_run=True) == 2
    assert not (tmp_path / "data").exists()
