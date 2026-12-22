"""Filesystem permission checks for native runtime executables."""
from __future__ import annotations

import stat
import os
from pathlib import Path


def executable_accessible_as(path: Path, *, uid: int, gids: set[int], boundary: Path | None = None) -> bool:
    """Return whether a Unix account can traverse to and execute ``path``.

    This mode-bit check is deterministic and lets portable tests model a
    service account without switching users or changing host permissions.
    ACLs can grant additional access; native installers still verify with
    ``runuser`` immediately before registering the service.
    """
    try:
        target = path.resolve(strict=True)
        base = (boundary or Path('/')).resolve(strict=True)
        if target != base and base not in target.parents:
            return False
        directories = [target.parent, *target.parent.parents]
        for directory in directories:
            if directory == base.parent:
                break
            metadata = directory.stat()
            if not stat.S_ISDIR(metadata.st_mode) or not _has_bit(metadata, uid, gids, 0o1):
                return False
            if directory == base:
                break
        if target.parent == base:
            base_mode = base.stat()
            if not _has_bit(base_mode, uid, gids, 0o1):
                return False
        metadata = target.stat()
        return stat.S_ISREG(metadata.st_mode) and _has_bit(metadata, uid, gids, 0o1)
    except (OSError, RuntimeError):
        return False


def _has_bit(metadata: os.stat_result, uid: int, gids: set[int], bit: int) -> bool:
    if uid == metadata.st_uid:
        return bool(metadata.st_mode & (bit << 6))
    if metadata.st_gid in gids:
        return bool(metadata.st_mode & (bit << 3))
    return bool(metadata.st_mode & bit)
