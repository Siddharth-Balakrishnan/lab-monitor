"""Durable acknowledgments and transport interface for Phase 2."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol
import json

from agent.storage.files import atomic_json, read_json
from shared.events import utc_now


class EventTransport(Protocol):
    def send_events(self, events: list[dict[str, Any]]) -> list[str]: ...


class SyncState:
    def __init__(self, path: Path):
        self.path = path

    def read(self) -> dict[str, Any]:
        state = read_json(self.path, {"schema_version": 1, "acknowledged_event_ids": [], "last_successful_sync_at": None})
        if not isinstance(state, dict) or state.get("schema_version") != 1 or not isinstance(state.get("acknowledged_event_ids"), list):
            raise ValueError("invalid sync state")
        return state

    def ensure(self) -> dict[str, Any]:
        state = self.read()
        if not self.path.exists():
            atomic_json(self.path, state)
        return state

    def pending(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        acknowledged = set(self.read()["acknowledged_event_ids"])
        return [event for event in events if event["event_id"] not in acknowledged]

    def synchronize(self, events: list[dict[str, Any]], transport: EventTransport) -> list[str]:
        pending = []
        size = 0
        for event in self.pending(events):
            event_size = len(json.dumps(event, separators=(",", ":")).encode("utf-8"))
            if pending and (len(pending) >= 100 or size + event_size > 900_000):
                break
            pending.append(event)
            size += event_size
        if not pending:
            return []
        ids = transport.send_events(pending)
        offered = {event["event_id"] for event in pending}
        if any(event_id not in offered for event_id in ids):
            raise ValueError("transport acknowledged an unoffered event")
        state = self.read()
        state["acknowledged_event_ids"] = sorted(set(state["acknowledged_event_ids"]) | set(ids))
        if ids:
            state["last_successful_sync_at"] = utc_now()
        atomic_json(self.path, state)
        return ids
