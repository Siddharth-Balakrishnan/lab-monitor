"""Single-flight retries and bounded shutdown synchronization."""

from __future__ import annotations

import logging
import random
import threading
import time
from pathlib import Path
from typing import Callable

from agent.core.config import Config
from agent.core.session import AgentSession
from agent.sync.http import HTTPTransport
from agent.sync.state import SyncState
from agent.storage.files import atomic_json


class NetworkWorker:
    def __init__(self, directory: Path, config: Config, session: AgentSession, transport: HTTPTransport, *, monotonic: Callable[[], float] = time.monotonic, jitter: Callable[[], float] = random.random):
        self.config = config
        self.session = session
        self.transport = transport
        self.directory = directory
        self.state = SyncState(directory / "sync-state.json")
        self.lock = threading.Lock()
        self.monotonic = monotonic
        self.jitter = jitter
        self.next_heartbeat = 0.0
        self.next_sync = 0.0
        self.heartbeat_delay = config.retry_initial_seconds
        self.sync_delay = config.retry_initial_seconds
        self.logger = logging.getLogger("lab_monitor.network")

    def _backoff(self, current: float) -> float:
        return min(self.config.retry_maximum_seconds, current * 2)

    def tick(self) -> None:
        if not self.lock.acquire(blocking=False):
            return
        try:
            now = self.monotonic()
            request = self.directory / "sync-request"
            if request.exists():
                request.unlink(missing_ok=True)
                self.next_sync = 0.0
            if now >= self.next_heartbeat:
                try:
                    receipt = self.transport.send_heartbeat(self.session.power.boot_id())
                    if isinstance(receipt, dict) and receipt.get("received_at"):
                        atomic_json(self.directory / "heartbeat-state.json", {"schema_version": 1, "received_at": receipt["received_at"], "power_session_id": self.session.power.boot_id()})
                    self.heartbeat_delay = self.config.retry_initial_seconds
                    self.next_heartbeat = now + self.config.heartbeat_interval_seconds
                except Exception as exc:
                    self.logger.warning("heartbeat failed: %s", type(exc).__name__)
                    self.next_heartbeat = now + self.heartbeat_delay * (1 + 0.2 * self.jitter())
                    self.heartbeat_delay = self._backoff(self.heartbeat_delay)
            if now >= self.next_sync:
                try:
                    events = self.session.events()
                    self.state.synchronize(events, self.transport)
                    self.sync_delay = self.config.retry_initial_seconds
                    self.next_sync = now if self.state.pending(events) else now + self.config.sync_interval_seconds
                except Exception as exc:
                    self.logger.warning("event synchronization failed: %s", type(exc).__name__)
                    self.next_sync = now + self.sync_delay * (1 + 0.2 * self.jitter())
                    self.sync_delay = self._backoff(self.sync_delay)
        finally:
            self.lock.release()

    def shutdown_sync(self, budget: float) -> None:
        deadline = self.monotonic() + budget
        remaining = deadline - self.monotonic()
        if not self.lock.acquire(timeout=max(0, remaining)):
            return
        try:
            delay = self.config.retry_initial_seconds
            while (remaining := deadline - self.monotonic()) > 0:
                events = self.session.events()
                if not self.state.pending(events):
                    return
                try:
                    class DeadlineTransport:
                        def send_events(inner_self, batch: list[dict[str, object]]) -> list[str]:
                            return self.transport.send_events(batch, timeout=max(0.1, deadline - self.monotonic()))
                    acknowledged = self.state.synchronize(events, DeadlineTransport())
                    if not acknowledged:
                        time.sleep(min(delay, max(0, deadline - self.monotonic())))
                        delay = self._backoff(delay)
                except Exception as exc:
                    self.logger.warning("shutdown sync failed: %s", type(exc).__name__)
                    time.sleep(min(delay, max(0, deadline - self.monotonic())))
                    delay = self._backoff(delay)
        finally:
            self.lock.release()
