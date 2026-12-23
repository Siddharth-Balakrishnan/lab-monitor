"""Atomically relocate absolute paths in a staged enrollment config."""
from __future__ import annotations
import json, os, sys, tempfile

def main() -> None:
    path, old, new = sys.argv[1:]
    with open(path, encoding="utf-8") as stream:
        value = json.load(stream)
    for key, item in tuple(value.items()):
        if isinstance(item, str) and (item == old or item.startswith(old.rstrip("/") + "/")):
            value[key] = new + item[len(old):]
    raw = (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()
    fd, temporary = tempfile.mkstemp(prefix=".config-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, path)
        fd = os.open(os.path.dirname(path), os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(fd)
        finally: os.close(fd)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)

if __name__ == "__main__": main()
