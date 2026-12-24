"""Persistent central-forwarding cursor, without a Phase 3 transport."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from agent.storage.files import atomic_json, read_json
from shared.events import utc_now


class CentralForwarder(Protocol):
    def send_events(self, laboratory_id: str, events: list[dict[str, Any]]) -> list[str]: ...


class ForwardingState:
    def __init__(self, path: Path):
        self.path = path

    def read(self) -> dict[str, Any]:
        state = read_json(self.path, {"schema_version": 1, "acknowledged_event_ids": [], "last_successful_forward_at": None})
        if not isinstance(state, dict) or state.get("schema_version") != 1 or not isinstance(state.get("acknowledged_event_ids"), list):
            raise ValueError("invalid forwarding state")
        return state

    def mark_status_success(self) -> None:
        state = self.read()
        state["last_successful_status_at"] = utc_now()
        if state.get("last_failure", {}).get("stage") == "status":
            state.pop("last_failure", None)
        atomic_json(self.path, state)

    def mark_failure(self, stage: str, error_type: str) -> None:
        """Persist only bounded error categories, never transport messages/secrets."""
        if stage not in {"status", "events", "crl", "enrollment", "migration"}:
            raise ValueError("invalid forwarding stage")
        state = self.read()
        state["last_failure"] = {"stage": stage, "error_type": error_type[:80], "at": utc_now()}
        atomic_json(self.path, state)

    def mark_success(self, stage: str) -> None:
        if stage not in {"crl", "enrollment", "migration"}:
            raise ValueError("invalid forwarding stage")
        state = self.read()
        if stage != "crl" and state.get("last_failure", {}).get("stage") != stage:
            return
        state[f"last_successful_{stage}_at"] = utc_now()
        if state.get("last_failure", {}).get("stage") == stage:
            state.pop("last_failure", None)
        atomic_json(self.path, state)

    def pending(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        acknowledged = set(self.read()["acknowledged_event_ids"])
        return [event for event in events if event["event_id"] not in acknowledged]

    def acknowledge(self, offered: list[dict[str, Any]], ids: list[str]) -> None:
        if not set(ids) <= {event["event_id"] for event in offered}:
            raise ValueError("unoffered forwarding acknowledgment")
        state = self.read()
        state["acknowledged_event_ids"] = sorted(set(state["acknowledged_event_ids"]) | set(ids))
        if ids:
            state["last_successful_forward_at"] = utc_now()
            if state.get("last_failure", {}).get("stage") == "events":
                state.pop("last_failure", None)
        atomic_json(self.path, state)
