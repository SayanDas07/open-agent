"""The engine's resumable state, saved to the database after every node."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

MAIN_LANE = "main"


@dataclass(slots=True)
class Activation:
    """A node that is due to run, in a lane (worktree), reached through an edge."""

    node: str
    lane: str
    via: int | None = None


@dataclass(slots=True)
class Lane:
    """A worktree branch. ``main`` is the run branch; others are parallel branches."""

    name: str
    branch: str
    path: str
    parent: str | None
    merged: bool = False


@dataclass(slots=True)
class EngineState:
    """Everything needed to continue a run.

    Attributes
    ----------
    queue
        Activations waiting to start. Ones interrupted by Ctrl+C go back here.
    waiting
        Human nodes waiting for an answer.
    failed
        The activation whose failure stopped the run; re-run on resume.
    arrivals
        For ``wait: all`` nodes: incoming edges (and their lanes) seen so far.
    loop_counts
        Times each loop edge has fired, by edge index.
    rounds
        Completed runs per node.
    results
        The latest result of every node, as templates and conditions see it.
    """

    lanes: dict[str, Lane]
    queue: list[Activation] = field(default_factory=list)
    waiting: list[Activation] = field(default_factory=list)
    failed: list[Activation] = field(default_factory=list)
    arrivals: dict[str, list[tuple[int, str]]] = field(default_factory=dict)
    loop_counts: dict[str, int] = field(default_factory=dict)
    rounds: dict[str, int] = field(default_factory=dict)
    results: dict[str, dict[str, Any]] = field(default_factory=dict)
    end_reached: bool = False
    started: bool = False
    node_starts: int = 0
    elapsed: float = 0.0

    def to_dict(self, running: list[Activation]) -> dict[str, Any]:
        """Serialize; activations still running are saved as queued, to re-run on resume."""
        data = asdict(self)
        data["queue"] = [asdict(a) for a in running] + data["queue"]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EngineState:
        """Rebuild from :meth:`to_dict` output."""
        return cls(
            lanes={k: Lane(**v) for k, v in data["lanes"].items()},
            queue=[Activation(**a) for a in data.get("queue", [])],
            waiting=[Activation(**a) for a in data.get("waiting", [])],
            failed=[Activation(**a) for a in data.get("failed", [])],
            arrivals={
                k: [(int(i), str(lane)) for i, lane in v]
                for k, v in data.get("arrivals", {}).items()
            },
            loop_counts={str(k): int(v) for k, v in data.get("loop_counts", {}).items()},
            rounds={str(k): int(v) for k, v in data.get("rounds", {}).items()},
            results=dict(data.get("results", {})),
            end_reached=bool(data.get("end_reached")),
            started=bool(data.get("started")),
            elapsed=float(data.get("elapsed", 0)),
            node_starts=int(data.get("node_starts", sum(data.get("rounds", {}).values()))),
        )

    def requeue_for_resume(self) -> None:
        """Put failed and waiting activations back in the queue."""
        self.queue = [*self.failed, *self.waiting, *self.queue]
        self.failed = []
        self.waiting = []
