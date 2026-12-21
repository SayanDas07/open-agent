"""Where each node of a workflow is drawn, kept apart from the workflow file.

The workflow YAML stays exactly what ``openagent run`` reads. Positions live in a
small JSON file per workflow in openagent's data folder. Losing it loses nothing a
run needs: the nodes are placed again automatically.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from src.gui.layout import Point
from src.utils.files import write_atomic


class PositionStore:
    """Reads and writes node positions, one file per workflow file.

    Parameters
    ----------
    folder
        Where the files go, usually ``Paths.layouts_dir``.
    """

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def file_for(self, workflow: Path) -> Path:
        """Return the positions file of a workflow file, named after its full path."""
        resolved = str(workflow.expanduser().resolve())
        digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:16]
        return self.folder / f"{workflow.stem}-{digest}.json"

    def load(self, workflow: Path) -> dict[str, Point]:
        """Positions saved for a workflow; none if the file is missing or broken."""
        try:
            raw = json.loads(self.file_for(workflow).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        positions: dict[str, Point] = {}
        for node_id, value in raw.items():
            point = _point(value)
            if isinstance(node_id, str) and point is not None:
                positions[node_id] = point
        return positions

    def save(self, workflow: Path, positions: dict[str, Point]) -> None:
        """Save positions for a workflow, replacing the old file whole."""
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        content = {node_id: [x, y] for node_id, (x, y) in positions.items()}
        write_atomic(self.file_for(workflow), json.dumps(content, indent=2) + "\n")


def _point(value: object) -> Point | None:
    if not isinstance(value, list) or len(value) != 2:
        return None
    x, y = value
    numbers = all(isinstance(v, int | float) and not isinstance(v, bool) for v in (x, y))
    if not numbers or not all(math.isfinite(v) for v in (x, y)):
        return None
    return (float(x), float(y))
