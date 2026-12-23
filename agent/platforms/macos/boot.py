"""macOS boot identity; shutdown is never inferred from daemon termination."""
from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from uuid import UUID
from typing import Callable

import psutil

from shared.events import utc_string


class MacOSPowerSession:
    operating_system = "macos"
    timestamp_source = "os_boot_time"
    recover_unfinished_as_unexpected = False

    def __init__(self, *, sysctl: Callable[[str], str] | None = None, boot_time: Callable[[], float] | None = None):
        self._sysctl = sysctl or self._read_sysctl
        self._boot_time = boot_time or psutil.boot_time

    @staticmethod
    def _read_sysctl(key: str) -> str:
        result = subprocess.run(["/usr/sbin/sysctl", "-n", key], capture_output=True, text=True, timeout=3, check=True)
        return result.stdout.strip()

    def boot_id(self) -> str:
        try:
            return "macos:" + str(UUID(self._sysctl("kern.bootsessionuuid").strip()))
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError("macOS boot session UUID unavailable; refusing to invent a power session") from exc

    def boot_timestamp(self) -> str:
        return utc_string(datetime.fromtimestamp(self._boot_time(), timezone.utc))
