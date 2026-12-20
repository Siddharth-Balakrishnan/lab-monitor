"""Linux service loop with independent local persistence and network retries."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from agent.core.config import load_config
from agent.core.logging import configure_logging
from agent.core.session import AgentSession
from agent.platforms.linux.boot import LinuxPowerSession
from agent.platforms.linux.logind import ShutdownWatcher
from agent.storage.files import ensure_directory
from agent.storage.lock import AgentLock
from agent.sync.http import HTTPTransport
from agent.sync.state import SyncState
from agent.sync.worker import NetworkWorker


async def run(directory: Path) -> None:
    ensure_directory(directory)
    with AgentLock(directory / "agent.lock"):
        config = load_config(directory, update_hostname=True)
        configure_logging(directory)
        logger = logging.getLogger("lab_monitor.runtime")
        session = AgentSession(directory, config, LinuxPowerSession())
        session.start()
        SyncState(directory / "sync-state.json").ensure()
        transport = HTTPTransport(config)
        network = NetworkWorker(directory, config, session, transport)

        def on_shutdown() -> None:
            session.confirmed_shutdown()
            network.shutdown_sync(config.shutdown_budget_seconds)

        watcher = ShutdownWatcher(on_shutdown, on_cancel=lambda: logger.warning("logind shutdown preparation canceled or reset; review recorded shutdown event"))
        try:
            await watcher.start()
        except Exception:
            logger.exception("logind watcher unavailable; confirmed shutdown capture degraded")
        try:
            next_checkpoint = 0.0
            network_task: asyncio.Task[None] | None = None
            while True:
                now = time.monotonic()
                if now >= next_checkpoint:
                    session.checkpoint()
                    next_checkpoint = now + config.heartbeat_interval_seconds
                if network_task is None or network_task.done():
                    if network_task is not None:
                        await network_task
                    network_task = asyncio.create_task(asyncio.to_thread(network.tick))
                await asyncio.sleep(1)
        finally:
            watcher.close()
            transport.close()


def main(directory: Path) -> None:
    asyncio.run(run(directory))
