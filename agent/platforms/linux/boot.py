"""Linux kernel boot identity and estimated boot timestamp."""

from __future__ import annotations

from pathlib import Path

import psutil

from shared.events import utc_string
from datetime import datetime, timezone


class LinuxPowerSession:
    def boot_id(self) -> str:
        return "linux:" + str(__import__("uuid").UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip()))

    def boot_timestamp(self) -> str:
        return utc_string(datetime.fromtimestamp(psutil.boot_time(), timezone.utc))
