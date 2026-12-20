"""On-disk layout of one run.

::

    runs/<run-id>/
        events.jsonl              every normalized event, one JSON object per line
        raw/<name>.log            the agent's raw stdout/stderr, for adapter debugging
        artifacts/<node>/...      files a node produced
        worktree/                 the run's git worktree (workflow runs)
        lanes/<node>/             worktrees of parallel branches

Folders are created ``0700`` and files ``0600``: agent output can contain
anything the agent read.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import tempfile
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from src.utils.clock import utc_now

_DIR_MODE = 0o700
_FILE_MODE = 0o600


def new_run_id() -> str:
    """Return a sortable, readable run ID such as ``20261220-013000-a1b2c3``."""
    return f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"


def _jsonable(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    return str(value)


def _append(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, _FILE_MODE)
    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        handle.write(text)


class RunFolder:
    """Creates and writes one run's folder."""

    def __init__(self, root: Path) -> None:
        self.root = root

    @classmethod
    def open(cls, runs_dir: Path, run_id: str) -> RunFolder:
        """Open an existing run's folder.

        Raises
        ------
        FileNotFoundError
            If the folder does not exist.
        """
        root = runs_dir / run_id
        if not root.is_dir():
            raise FileNotFoundError(root)
        return cls(root)

    @classmethod
    def create(cls, runs_dir: Path, run_id: str) -> RunFolder:
        """Create the folder for a new run.

        Raises
        ------
        FileExistsError
            If the run folder already exists.
        """
        runs_dir.mkdir(parents=True, exist_ok=True, mode=_DIR_MODE)
        root = runs_dir / run_id
        root.mkdir(mode=_DIR_MODE)
        (root / "raw").mkdir(mode=_DIR_MODE)
        (root / "artifacts").mkdir(mode=_DIR_MODE)
        return cls(root)

    @property
    def events_path(self) -> Path:
        """The run's event log."""
        return self.root / "events.jsonl"

    def artifacts_dir(self, node_id: str) -> Path:
        """Return (creating it) the artifact folder of one node."""
        path = self.root / "artifacts" / node_id
        path.mkdir(parents=True, exist_ok=True, mode=_DIR_MODE)
        return path

    def log_event(self, node_id: str | None, record: Any) -> None:
        """Append one record (an AgentEvent or a dict) to ``events.jsonl``.

        Written synchronously and in order, so the log is complete up to the
        moment of a crash.
        """
        body = asdict(record) if is_dataclass(record) and not isinstance(record, type) else record
        line = {"ts": utc_now(), "node": node_id, **body}
        _append(self.events_path, json.dumps(line, default=_jsonable, ensure_ascii=False) + "\n")

    @property
    def worktree_path(self) -> Path:
        """Where the run's git worktree lives."""
        return self.root / "worktree"

    def lane_path(self, lane: str) -> Path:
        """Where a parallel branch's worktree lives."""
        return self.root / "lanes" / lane

    def raw_logger(self, name: str) -> RawLog:
        """Return a writer for one prompt's raw agent output (``raw/<name>.log``)."""
        return RawLog(self.root / "raw" / f"{name}.log")

    def copy_artifact(self, node_id: str, source: Path, name: str) -> Path:
        """Copy a file a node produced into its artifact folder."""
        target = self.artifacts_dir(node_id) / name
        target.parent.mkdir(parents=True, exist_ok=True, mode=_DIR_MODE)
        shutil.copyfile(source, target)
        target.chmod(_FILE_MODE)
        return target

    def write_artifact(self, node_id: str, name: str, content: str) -> Path:
        """Write a text artifact for a node and return its path."""
        path = self.artifacts_dir(node_id) / name
        path.parent.mkdir(parents=True, exist_ok=True, mode=_DIR_MODE)
        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".artifact-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return path


class RawLog:
    """Appends raw agent output lines, tagged with their stream."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def __call__(self, line: str, stream: Literal["stdout", "stderr"]) -> None:
        """Record one line."""
        _append(self.path, f"{'out' if stream == 'stdout' else 'err'} {line}\n")
