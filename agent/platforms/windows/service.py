"""Native SCM service. Imported only on Windows with pywin32 installed."""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

import win32event
import win32service
import win32serviceutil

from agent.core.config import load_config
from agent.core.logging import configure_logging
from agent.core.session import AgentSession
from agent.platforms.windows.boot import WindowsPowerSession
from agent.storage.files import ensure_directory
from agent.storage.lock import AgentLock
from agent.sync.http import HTTPTransport
from agent.sync.state import SyncState
from agent.sync.worker import NetworkWorker

SERVICE_NAME = "LabMonitorAgent"


def default_directory() -> Path:
    return Path(os.environ.get("LAB_MONITOR_DATA_DIR", str(Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "LabMonitor")))


class LabMonitorService(win32serviceutil.ServiceFramework):
    _svc_name_ = SERVICE_NAME
    _svc_display_name_ = "Lab Monitor Agent"
    _svc_description_ = "Records laboratory computer power events and sends heartbeats to its laboratory node."

    def __init__(self, args):
        super().__init__(args)
        self.stop_event = win32event.CreateEvent(None, 0, 0, None)
        self.stopping = threading.Event()
        self.shutdown_requested = False
        self.session = None
        self.network = None
        self.config = None

    def GetAcceptedControls(self):
        return super().GetAcceptedControls() | win32service.SERVICE_ACCEPT_PRESHUTDOWN

    def SvcStop(self):
        # An ordinary SCM stop, including an upgrade, is never a power event.
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        self.stopping.set()
        win32event.SetEvent(self.stop_event)

    def SvcOtherEx(self, control, event_type, data):
        if control == win32service.SERVICE_CONTROL_PRESHUTDOWN:
            self._shutdown()

    def _shutdown(self):
        if self.shutdown_requested:
            return
        self.shutdown_requested = True
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING, waitHint=5000)
        if self.session is not None and self.network is not None and self.config is not None:
            self.session.confirmed_shutdown()  # fsync before network
            self.network.shutdown_sync(self.config.shutdown_budget_seconds)
        self.stopping.set()
        win32event.SetEvent(self.stop_event)

    def SvcDoRun(self):
        directory = default_directory()
        ensure_directory(directory)
        with AgentLock(directory / "agent.lock"):
            configure_logging(directory)
            logger = logging.getLogger("lab_monitor.windows")
            self.config = load_config(directory, update_hostname=True)
            self.session = AgentSession(directory, self.config, WindowsPowerSession(directory))
            self.session.start()
            SyncState(directory / "sync-state.json").ensure()
            transport = HTTPTransport(self.config, operating_system="windows")
            self.network = NetworkWorker(directory, self.config, self.session, transport)
            try:
                next_checkpoint = 0.0
                while not self.stopping.is_set():
                    now = time.monotonic()
                    if now >= next_checkpoint:
                        self.session.checkpoint()
                        next_checkpoint = now + self.config.heartbeat_interval_seconds
                    self.network.tick()
                    win32event.WaitForSingleObject(self.stop_event, 1000)
            finally:
                transport.close()
                logger.info("Windows service stopped")


def main():
    import sys
    if len(sys.argv) == 1:
        import servicemanager
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(LabMonitorService)
        servicemanager.StartServiceCtrlDispatcher()
    else:
        win32serviceutil.HandleCommandLine(LabMonitorService)


if __name__ == "__main__":
    main()
