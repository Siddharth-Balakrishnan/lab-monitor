"""Windows kernel boot and user-visible power-session reconciliation."""
from __future__ import annotations

import socket
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import psutil

from agent.storage.files import atomic_json, read_json
from shared.events import utc_now, utc_string


class WindowsPowerSession:
    operating_system = "windows"

    def __init__(self, directory: Path, *, boot_epoch: float | None = None, observed_at: str | None = None):
        self.hostname = socket.gethostname()
        kernel_epoch = boot_epoch if boot_epoch is not None else psutil.boot_time()
        observed = observed_at or utc_now()
        path = directory / "windows-power-state.json"
        saved = read_json(path, {})
        if not isinstance(saved, dict):
            saved = {}
        session = read_json(directory / "session-state.json", {})
        previous = saved.get("session_id")
        kernel_changed = not isinstance(saved.get("kernel_boot_epoch"), (int, float)) or abs(kernel_epoch - saved["kernel_boot_epoch"]) > 5
        confirmed_end = isinstance(session, dict) and session.get("power_session_id") == previous and bool(session.get("shutdown_event_id"))
        if not previous or kernel_changed or confirmed_end:
            self._id = "windows:" + str(uuid4())
            self._timestamp = utc_string(datetime.fromtimestamp(kernel_epoch, timezone.utc)) if kernel_changed else observed
            self.timestamp_source = "os_boot_time" if kernel_changed else "agent_clock"
            atomic_json(path, {"schema_version": 1, "kernel_boot_epoch": kernel_epoch, "session_id": self._id, "startup_at": self._timestamp, "timestamp_source": self.timestamp_source})
        else:
            self._id = previous
            self._timestamp = saved["startup_at"]
            self.timestamp_source = saved.get("timestamp_source", "agent_clock")

    def boot_id(self) -> str:
        return self._id

    def boot_timestamp(self) -> str:
        return self._timestamp
