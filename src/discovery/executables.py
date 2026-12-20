"""Locate agent binaries."""

from __future__ import annotations

import os
import shutil
from pathlib import Path


def find_executable(name: str, path_env: str | None) -> str | None:
    """Find an executable the way a shell would, minus the unsafe parts.

    A name containing a slash is treated as a path and checked directly.
    Otherwise ``PATH`` is searched in order, ignoring empty and relative
    entries, so a planted binary in the current directory is never picked up.

    Parameters
    ----------
    name
        Binary name (``agent``) or path (``/opt/agent/bin/agent``).
    path_env
        The ``PATH`` value to search.

    Returns
    -------
    str or None
        The absolute path, or ``None`` when nothing executable matches.
    """
    if "/" in name:
        path = Path(name).expanduser().resolve()
        return str(path) if path.is_file() and os.access(path, os.X_OK) else None
    safe_dirs = [d for d in (path_env or "").split(os.pathsep) if d and os.path.isabs(d)]
    if not safe_dirs:
        return None
    return shutil.which(name, path=os.pathsep.join(safe_dirs))
