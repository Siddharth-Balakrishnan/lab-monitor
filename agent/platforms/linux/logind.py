"""logind shutdown signal with a delay inhibitor held before notification."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable

from dbus_next import BusType, Message, MessageType
from dbus_next.aio import MessageBus

DEST = "org.freedesktop.login1"
PATH = "/org/freedesktop/login1"
IFACE = "org.freedesktop.login1.Manager"


class ShutdownWatcher:
    def __init__(self, on_shutdown: Callable[[], None], on_cancel: Callable[[], None] | None = None):
        self.on_shutdown = on_shutdown
        self.on_cancel = on_cancel
        self.bus: MessageBus | None = None
        self.inhibitor_fd: int | None = None
        self.stopping = asyncio.Event()
        self.logger = logging.getLogger("lab_monitor.logind")

    async def start(self) -> None:
        self.bus = await MessageBus(bus_type=BusType.SYSTEM, negotiate_unix_fd=True).connect()
        match = f"type='signal',sender='{DEST}',interface='{IFACE}',member='PrepareForShutdown',path='{PATH}'"
        reply = await self.bus.call(Message(destination="org.freedesktop.DBus", path="/org/freedesktop/DBus", interface="org.freedesktop.DBus", member="AddMatch", signature="s", body=[match]))
        if reply.message_type == MessageType.ERROR:
            raise RuntimeError(f"D-Bus AddMatch failed: {reply.error_name}")
        self.bus.add_message_handler(self._handle)
        await self._inhibit()

    async def _inhibit(self) -> None:
        assert self.bus is not None
        reply = await self.bus.call(Message(destination=DEST, path=PATH, interface=IFACE, member="Inhibit", signature="ssss", body=["shutdown", "Lab Monitor", "Persist confirmed shutdown event", "delay"]))
        if reply.message_type == MessageType.ERROR or not reply.unix_fds:
            raise RuntimeError(f"logind delay inhibitor unavailable: {reply.error_name}")
        self.inhibitor_fd = reply.unix_fds[reply.body[0]]

    def _handle(self, message: Message) -> None:
        if message.message_type != MessageType.SIGNAL or message.interface != IFACE or message.member != "PrepareForShutdown" or message.path != PATH:
            return
        if message.body == [True]:
            try:
                self.on_shutdown()
            except Exception:
                self.logger.exception("failed to persist confirmed shutdown")
            finally:
                self._release()
                self.stopping.set()
        elif message.body == [False]:
            self.stopping.clear()
            if self.on_cancel:
                self.on_cancel()
            if self.inhibitor_fd is None:
                asyncio.create_task(self._inhibit())

    def _release(self) -> None:
        if self.inhibitor_fd is not None:
            os.close(self.inhibitor_fd)
            self.inhibitor_fd = None

    def close(self) -> None:
        self._release()
        if self.bus is not None:
            self.bus.disconnect()
