"""Reconcile durable events with current boot and confirmed OS shutdown."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from agent.core.config import Config
from agent.platforms.base import PowerSession
from agent.storage.files import append_jsonl, atomic_json, read_json, read_jsonl
from shared.events import new_event, utc_now, validate_event


class AgentSession:
    def __init__(self, directory: Path, config: Config, power: PowerSession, clock: Callable[[], str] = utc_now):
        self.directory = directory
        self.config = config
        self.power = power
        self.clock = clock
        self.events_path = directory / "events.jsonl"
        self.state_path = directory / "session-state.json"

    def events(self) -> list[dict[str, Any]]:
        return [validate_event(event) for event in read_jsonl(self.events_path, repair_tail=True)]

    def _state(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        saved = read_json(self.state_path, {})
        if not isinstance(saved, dict):
            saved = {}
        last_active = saved.get("last_known_active_at")
        last_session = None
        startup_id = None
        shutdown_id = None
        for event in events:
            if event["event_type"] == "startup":
                last_session = event["power_session_id"]
                startup_id = event["event_id"]
                shutdown_id = None
            elif event["event_type"] == "shutdown" and event["power_session_id"] == last_session:
                shutdown_id = event["event_id"]
        if saved.get("power_session_id") != last_session:
            last_active = None
        return {"schema_version": 1, "power_session_id": last_session, "startup_event_id": startup_id, "shutdown_event_id": shutdown_id, "last_known_active_at": last_active}

    def _append(self, event: dict[str, Any]) -> None:
        append_jsonl(self.events_path, event)

    def start(self) -> list[dict[str, Any]]:
        current = self.power.boot_id()
        boot_time = self.power.boot_timestamp()
        if not current or not boot_time:
            raise RuntimeError("boot identity unavailable")
        events = self.events()
        state = self._state(events)
        created = []
        previous = state["power_session_id"]
        if previous == current:
            atomic_json(self.state_path, state)
            return created
        if previous and getattr(self.power, "recover_unfinished_as_unexpected", True) and not state["shutdown_event_id"] and not any(event["event_type"] == "unexpected_shutdown" and event["power_session_id"] == previous for event in events):
            last_active = state["last_known_active_at"] or next(event["event_timestamp"] for event in reversed(events) if event["event_type"] == "startup" and event["power_session_id"] == previous)
            recovery = new_event(device_id=self.config.device_id, laboratory_id=self.config.laboratory_id, system_hostname=self.config.system_hostname, display_name=self.config.display_name, operating_system=getattr(self.power, "operating_system", "linux"), power_session_id=previous, event_type="unexpected_shutdown", event_timestamp=self.clock(), timestamp_source="recovery_observation", metadata={"last_known_active_at": last_active, "exact_shutdown_at": None})
            self._append(recovery)
            created.append(recovery)
        startup = new_event(device_id=self.config.device_id, laboratory_id=self.config.laboratory_id, system_hostname=self.config.system_hostname, display_name=self.config.display_name, operating_system=getattr(self.power, "operating_system", "linux"), power_session_id=current, event_type="startup", event_timestamp=boot_time, timestamp_source=getattr(self.power, "timestamp_source", "os_boot_time"))
        self._append(startup)
        created.append(startup)
        atomic_json(self.state_path, {"schema_version": 1, "power_session_id": current, "startup_event_id": startup["event_id"], "shutdown_event_id": None, "last_known_active_at": self.clock()})
        return created

    def checkpoint(self) -> None:
        state = read_json(self.state_path, {})
        if state.get("power_session_id") == self.power.boot_id() and not state.get("shutdown_event_id"):
            state["last_known_active_at"] = self.clock()
            atomic_json(self.state_path, state)

    def confirmed_shutdown(self) -> dict[str, Any] | None:
        current = self.power.boot_id()
        events = self.events()
        state = self._state(events)
        if state["power_session_id"] != current or state["shutdown_event_id"]:
            return None
        event = new_event(device_id=self.config.device_id, laboratory_id=self.config.laboratory_id, system_hostname=self.config.system_hostname, display_name=self.config.display_name, operating_system=getattr(self.power, "operating_system", "linux"), power_session_id=current, event_type="shutdown", event_timestamp=self.clock(), timestamp_source="os_shutdown_notification")
        self._append(event)
        state["shutdown_event_id"] = event["event_id"]
        atomic_json(self.state_path, state)
        return event
