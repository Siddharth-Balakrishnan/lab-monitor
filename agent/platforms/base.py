"""Power-session abstraction for future OS adapters."""

from __future__ import annotations

from typing import Protocol


class PowerSession(Protocol):
    def boot_id(self) -> str: ...
    def boot_timestamp(self) -> str: ...
