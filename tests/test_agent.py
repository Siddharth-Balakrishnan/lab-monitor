from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.core.config import Config, initialize_config, load_config
from agent.cli import main as cli_main
from agent.core.session import AgentSession
from agent.platforms.linux.logind import ShutdownWatcher, IFACE, PATH
from agent.storage.files import append_jsonl, atomic_json, read_jsonl
from agent.storage.lock import AgentLock
from agent.sync.state import SyncState
from shared.events import parse_utc, validate_event
from dbus_next import Message, MessageType
import os


class FakePower:
    def __init__(self, token: str = "linux:one", boot: str = "2026-12-19T08:00:00Z"):
        self.token = token
        self.boot = boot

    def boot_id(self) -> str:
        return self.token

    def boot_timestamp(self) -> str:
        return self.boot


def config(tmp_path: Path) -> Config:
    return initialize_config(tmp_path, laboratory_id="LAB-01", heartbeat_node_url="http://localhost:8000", credential_file=str(tmp_path / "credential"), hostname="old-host")


def session(tmp_path: Path, cfg: Config, power: FakePower) -> AgentSession:
    return AgentSession(tmp_path, cfg, power, clock=lambda: "2026-12-19T08:01:00Z")


def test_first_startup_and_same_boot_restart(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    power = FakePower()
    assert [event["event_type"] for event in session(tmp_path, cfg, power).start()] == ["startup"]
    assert session(tmp_path, cfg, power).start() == []
    assert [event["event_type"] for event in read_jsonl(tmp_path / "events.jsonl")] == ["startup"]


def test_normal_shutdown_and_next_boot(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    power = FakePower()
    agent = session(tmp_path, cfg, power)
    agent.start()
    assert agent.confirmed_shutdown()["event_type"] == "shutdown"
    assert agent.confirmed_shutdown() is None
    power.token = "linux:two"
    power.boot = "2026-12-20T08:00:00Z"
    agent.start()
    assert [event["event_type"] for event in agent.events()] == ["startup", "shutdown", "startup"]


def test_service_restart_and_unexpected_agent_termination(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    power = FakePower()
    session(tmp_path, cfg, power).start()
    # No OS callback on process exit or service restart.
    session(tmp_path, cfg, power).checkpoint()
    assert session(tmp_path, cfg, power).start() == []
    assert [event["event_type"] for event in read_jsonl(tmp_path / "events.jsonl")] == ["startup"]


def test_unclean_power_loss_recovery_preserves_last_active(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    power = FakePower()
    agent = session(tmp_path, cfg, power)
    agent.start()
    agent.checkpoint()
    power.token = "linux:two"
    power.boot = "2026-12-20T08:00:00Z"
    agent.start()
    events = agent.events()
    assert [event["event_type"] for event in events] == ["startup", "unexpected_shutdown", "startup"]
    assert events[1]["metadata"] == {"last_known_active_at": "2026-12-19T08:01:00Z", "exact_shutdown_at": None}
    assert events[1]["event_timestamp"] == "2026-12-19T08:01:00Z"


def test_rebuild_after_interrupted_state_write(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    power = FakePower()
    agent = session(tmp_path, cfg, power)
    agent.start()
    (tmp_path / "session-state.json").unlink()
    assert agent.start() == []
    agent.confirmed_shutdown()
    (tmp_path / "session-state.json").unlink()
    assert agent.confirmed_shutdown() is None
    assert len(agent.events()) == 2


def test_device_identity_update_and_hostname_change(tmp_path: Path) -> None:
    first = config(tmp_path)
    second = initialize_config(tmp_path, laboratory_id="LAB-01", heartbeat_node_url="http://localhost:9000", credential_file=str(tmp_path / "credential"), hostname="new-host")
    assert second.device_id == first.device_id
    assert load_config(tmp_path, hostname="third-host").device_id == first.device_id
    assert load_config(tmp_path, hostname="third-host", update_hostname=True).system_hostname == "third-host"
    with pytest.raises(ValueError):
        initialize_config(tmp_path, laboratory_id="LAB-02", heartbeat_node_url="http://localhost:8000", credential_file="x")


@pytest.mark.parametrize("change", [{"laboratory_id": "../bad"}, {"heartbeat_node_url": "http://example.com"}, {"heartbeat_interval_seconds": 0}, {"display_name": ""}, {"schema_version": 9}])
def test_invalid_configuration(tmp_path: Path, change: dict[str, object]) -> None:
    data = config(tmp_path).to_dict()
    data.update(change)
    with pytest.raises(ValueError):
        Config.from_dict(data)


def test_incomplete_jsonl_tail_is_archived_and_valid_history_kept(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    agent = session(tmp_path, cfg, FakePower())
    agent.start()
    with (tmp_path / "events.jsonl").open("ab") as stream:
        stream.write(b'{"partial":')
    assert agent.start() == []
    assert len(agent.events()) == 1
    archived = list(tmp_path.glob("events.jsonl.incomplete-*"))
    assert len(archived) == 1 and archived[0].read_bytes() == b'{"partial":'
    assert (tmp_path / "events.jsonl").read_bytes().endswith(b"\n")


def test_corrupt_complete_record_is_rejected_without_discarding_file(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    agent = session(tmp_path, cfg, FakePower())
    agent.start()
    with (tmp_path / "events.jsonl").open("ab") as stream:
        stream.write(b"not-json\n")
    with pytest.raises(ValueError):
        agent.start()
    assert b"not-json\n" in (tmp_path / "events.jsonl").read_bytes()


def test_agent_lock_excludes_concurrent_instance(tmp_path: Path) -> None:
    with AgentLock(tmp_path / "agent.lock"):
        with pytest.raises(RuntimeError):
            with AgentLock(tmp_path / "agent.lock"):
                pass
    with AgentLock(tmp_path / "agent.lock"):
        pass


def test_sync_state_offline_acknowledgment_and_local_retention(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    agent = session(tmp_path, cfg, FakePower())
    agent.start()
    events = agent.events()
    sync = SyncState(tmp_path / "sync-state.json")

    class Offline:
        def send_events(self, events: list[dict[str, object]]) -> list[str]:
            raise OSError("offline")

    class Ack:
        def send_events(self, events: list[dict[str, object]]) -> list[str]:
            return [event["event_id"] for event in events]

    with pytest.raises(OSError):
        sync.synchronize(events, Offline())
    assert len(sync.pending(events)) == 1
    ids = sync.synchronize(events, Ack())
    assert len(ids) == 1
    assert SyncState(tmp_path / "sync-state.json").pending(events) == []
    assert len(agent.events()) == 1
    (tmp_path / "sync-state.json").unlink()
    assert len(sync.pending(events)) == 1  # safe resend after lost state


def test_atomic_json_and_event_schema(tmp_path: Path) -> None:
    target = tmp_path / "state.json"
    atomic_json(target, {"ok": True})
    assert json.loads(target.read_text()) == {"ok": True}
    cfg = config(tmp_path)
    event = session(tmp_path, cfg, FakePower()).start()[0]
    validate_event(event)
    assert parse_utc(event["event_timestamp"]).tzinfo is not None
    invalid = dict(event, event_type="shutdown")
    with pytest.raises(ValueError):
        validate_event(invalid)


def test_cli_commands_redact_credentials_and_export(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    credential = tmp_path / "credential"
    credential.write_text("secret-value")
    assert cli_main(["--data-dir", str(tmp_path), "config", "init", "--lab", "LAB-01", "--node-url", "http://localhost:8000", "--credential-file", str(credential)]) == 0
    assert "[REDACTED]" in capsys.readouterr().out
    assert cli_main(["--data-dir", str(tmp_path), "config", "show"]) == 0
    output = capsys.readouterr().out
    assert str(credential) not in output and "secret-value" not in output
    assert cli_main(["--data-dir", str(tmp_path), "config", "set-name", "LAB-PC-01"]) == 0
    assert load_config(tmp_path).display_name == "LAB-PC-01"
    cfg = load_config(tmp_path)
    session(tmp_path, cfg, FakePower()).start()
    exported = tmp_path / "export.jsonl"
    assert cli_main(["--data-dir", str(tmp_path), "events", "export", "--output", str(exported)]) == 0
    assert json.loads(exported.read_text())["event_type"] == "startup"
    assert cli_main(["--data-dir", str(tmp_path), "status"]) == 0
    assert "pending_events" in capsys.readouterr().out
    assert cli_main(["--data-dir", str(tmp_path), "doctor"]) == 0


def test_only_logind_shutdown_signal_invokes_callback() -> None:
    seen: list[str] = []
    watcher = ShutdownWatcher(lambda: seen.append("shutdown"))
    read_fd, write_fd = os.pipe()
    watcher.inhibitor_fd = read_fd
    unrelated = Message.new_signal(PATH, IFACE, "PrepareForSleep", "b", [True])
    watcher._handle(unrelated)
    assert seen == []
    signal = Message.new_signal(PATH, IFACE, "PrepareForShutdown", "b", [True])
    watcher._handle(signal)
    assert seen == ["shutdown"] and watcher.stopping.is_set()
    assert watcher.inhibitor_fd is None
    os.close(write_fd)
