"""Durable JSON/JSONL primitives with a recoverable trailing fragment."""

from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from uuid import uuid4


def ensure_directory(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


def _sync_dir(path: Path) -> None:
    if os.name != "posix":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path: Path, payload: bytes, *, mode: int = 0o600) -> None:
    ensure_directory(path.parent)
    with NamedTemporaryFile(mode="wb", dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
        temp = Path(stream.name)
        os.chmod(temp, mode)
        try:
            if stream.write(payload) != len(payload):
                raise OSError("short atomic file write")
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
        _sync_dir(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def atomic_json(path: Path, value: Any) -> None:
    payload = (json.dumps(value, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")
    atomic_write(path, payload, mode=0o600)


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


def append_jsonl(path: Path, value: dict[str, Any]) -> None:
    ensure_directory(path.parent)
    payload = (json.dumps(value, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        if os.write(fd, payload) != len(payload):
            raise OSError("short JSONL write")
        os.fsync(fd)
    finally:
        os.close(fd)


def read_jsonl(path: Path, *, repair_tail: bool = False) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    data = path.read_bytes()
    last_newline = data.rfind(b"\n")
    complete = data[:last_newline + 1]
    fragment = data[last_newline + 1:]
    if fragment and repair_tail:
        archive = path.with_name(f"{path.name}.incomplete-{uuid4().hex}")
        fd = os.open(archive, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            if os.write(fd, fragment) != len(fragment):
                raise OSError("short incomplete-tail archive write")
            os.fsync(fd)
        finally:
            os.close(fd)
        with path.open("r+b") as stream:
            stream.truncate(len(complete))
            stream.flush()
            os.fsync(stream.fileno())
        _sync_dir(path.parent)
    result = []
    for number, line in enumerate(complete.splitlines(), 1):
        try:
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError("not an object")
            result.append(value)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError(f"invalid complete JSONL line {number} in {path}") from exc
    return result
