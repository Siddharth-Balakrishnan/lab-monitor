"""Structured, rotating local diagnostics."""

from __future__ import annotations

import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from shared.events import utc_now


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps({"timestamp": utc_now(), "level": record.levelname, "logger": record.name, "message": record.getMessage()}, separators=(",", ":"))


def configure_logging(directory: Path) -> None:
    handler = RotatingFileHandler(directory / "agent.log", maxBytes=2_000_000, backupCount=3)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger("lab_monitor")
    root.setLevel(logging.INFO)
    root.addHandler(handler)
