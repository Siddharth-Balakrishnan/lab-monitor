"""LaunchDaemon loop. SIGTERM stops the daemon, never records shutdown."""
from __future__ import annotations

import asyncio
import signal
import time
from pathlib import Path

from agent.core.config import load_config
from agent.core.logging import configure_logging
from agent.core.session import AgentSession
from agent.platforms.macos.boot import MacOSPowerSession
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
        session = AgentSession(directory, config, MacOSPowerSession())
        session.start()
        SyncState(directory / "sync-state.json").ensure()
        transport = HTTPTransport(config, operating_system="macos")
        network = NetworkWorker(directory, config, session, transport)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        next_checkpoint = 0.0
        task: asyncio.Task[None] | None = None
        try:
            while not stop.is_set():
                now = time.monotonic()
                if now >= next_checkpoint:
                    session.checkpoint()
                    next_checkpoint = now + config.heartbeat_interval_seconds
                if task is None or task.done():
                    if task is not None:
                        await task
                    task = asyncio.create_task(asyncio.to_thread(network.tick))
                try:
                    await asyncio.wait_for(stop.wait(), timeout=1)
                except asyncio.TimeoutError:
                    pass
            if task is not None:
                await task
        finally:
            transport.close()


def main(directory: Path) -> None:
    asyncio.run(run(directory))
