"""Repositories for runs, sessions and node runs."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from typing import Any, Literal

from src.adapters.base import PermissionLevel, Usage

RunStatus = Literal["pending", "running", "waiting", "succeeded", "failed", "cancelled"]
FinalStatus = Literal["succeeded", "failed", "cancelled"]
NodeRunStatus = Literal["pending", "running", "succeeded", "failed", "cancelled", "skipped"]
RunKind = Literal["exec", "workflow"]


@dataclass(frozen=True, slots=True)
class Run:
    """One execution (of a workflow, or of a single node)."""

    id: str
    kind: RunKind
    input: Any
    status: RunStatus
    cwd: str
    started_at: str
    ended_at: str | None
    workflow: str | None = None
    workflow_path: str | None = None
    workflow_hash: str | None = None
    repo: str | None = None
    base_branch: str | None = None
    base_commit: str | None = None
    branch: str | None = None
    worktree: str | None = None
    pid: int | None = None
    state: Any = None
    error: str | None = None
    merged_at: str | None = None
    discarded_at: str | None = None


@dataclass(frozen=True, slots=True)
class WorkflowRunInfo:
    """What a workflow run records when it starts."""

    workflow: str
    workflow_path: str
    workflow_hash: str
    repo: str
    base_branch: str | None
    base_commit: str
    branch: str
    worktree: str


@dataclass(frozen=True, slots=True)
class Session:
    """A named agent conversation that belongs to a run."""

    id: str
    run_id: str
    name: str
    agent: str
    agent_session_id: str | None
    created_at: str
    last_used_at: str


@dataclass(frozen=True, slots=True)
class NodeRun:
    """One execution of one node."""

    id: int
    run_id: str
    node_id: str
    attempt: int
    loop_round: int
    agent: str | None
    model: str | None
    effort: str | None
    permissions: PermissionLevel | None
    session_id: str | None
    status: NodeRunStatus
    output: Any
    usage: Usage | None
    error: str | None
    started_at: str | None
    ended_at: str | None
    lane: str | None = None
    commit_sha: str | None = None


def _json_or_none(value: Any) -> str | None:
    return None if value is None else json.dumps(value)


def _run(row: sqlite3.Row) -> Run:
    return Run(
        id=row["id"],
        kind=row["kind"],
        input=json.loads(row["input_json"]),
        status=row["status"],
        cwd=row["cwd"],
        started_at=row["started_at"],
        ended_at=row["ended_at"],
        workflow=row["workflow"],
        workflow_path=row["workflow_path"],
        workflow_hash=row["workflow_hash"],
        repo=row["repo"],
        base_branch=row["base_branch"],
        base_commit=row["base_commit"],
        branch=row["branch"],
        worktree=row["worktree"],
        pid=row["pid"],
        state=json.loads(row["state_json"]) if row["state_json"] else None,
        error=row["error"],
        merged_at=row["merged_at"],
        discarded_at=row["discarded_at"],
    )


class RunsRepository:
    """Reads and writes runs."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def create(
        self,
        run_id: str,
        input_: Any,
        cwd: str,
        started_at: str,
        *,
        workflow: WorkflowRunInfo | None = None,
        pid: int | None = None,
    ) -> None:
        """Record a new run in the ``running`` state."""
        info = asdict(workflow) if workflow else dict.fromkeys(WorkflowRunInfo.__dataclass_fields__)
        self._conn.execute(
            """
            INSERT INTO runs (id, kind, input_json, status, cwd, started_at, pid, workflow,
                              workflow_path, workflow_hash, repo, base_branch, base_commit,
                              branch, worktree)
            VALUES (:id, :kind, :input, 'running', :cwd, :started_at, :pid, :workflow,
                    :workflow_path, :workflow_hash, :repo, :base_branch, :base_commit,
                    :branch, :worktree)
            """,
            {
                "id": run_id,
                "kind": "workflow" if workflow else "exec",
                "input": json.dumps(input_),
                "cwd": cwd,
                "started_at": started_at,
                "pid": pid,
                **info,
            },
        )

    def finish(
        self, run_id: str, status: FinalStatus, ended_at: str, error: str | None = None
    ) -> None:
        """Record how a run ended."""
        self._conn.execute(
            "UPDATE runs SET status = ?, ended_at = ?, error = ?, pid = NULL WHERE id = ?",
            (status, ended_at, error, run_id),
        )

    def set_waiting(self, run_id: str) -> None:
        """Record that a run is waiting for the user."""
        self._conn.execute("UPDATE runs SET status = 'waiting', pid = NULL WHERE id = ?", (run_id,))

    def set_running(self, run_id: str, pid: int) -> None:
        """Record that a run is (again) being executed by process ``pid``."""
        self._conn.execute(
            "UPDATE runs SET status = 'running', pid = ?, ended_at = NULL, error = NULL"
            " WHERE id = ?",
            (pid, run_id),
        )

    def save_state(self, run_id: str, state: Any) -> None:
        """Store the engine snapshot used by resume."""
        self._conn.execute(
            "UPDATE runs SET state_json = ? WHERE id = ?", (json.dumps(state), run_id)
        )

    def set_workflow_file(self, run_id: str, path: str, digest: str) -> None:
        """Record the workflow file a resumed run continues with."""
        self._conn.execute(
            "UPDATE runs SET workflow_path = ?, workflow_hash = ? WHERE id = ?",
            (path, digest, run_id),
        )

    def mark_merged(self, run_id: str, at: str) -> None:
        """Record that the user merged the run branch."""
        self._conn.execute("UPDATE runs SET merged_at = ? WHERE id = ?", (at, run_id))

    def mark_discarded(self, run_id: str, at: str) -> None:
        """Record that the user discarded the run's branches and worktrees."""
        self._conn.execute("UPDATE runs SET discarded_at = ? WHERE id = ?", (at, run_id))

    def get(self, run_id: str) -> Run | None:
        """Return one run."""
        row = self._conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return _run(row) if row else None

    def list(self, limit: int) -> list[Run]:
        """Return the most recent runs, newest first."""
        rows = self._conn.execute(
            "SELECT * FROM runs ORDER BY started_at DESC, id DESC LIMIT ?", (limit,)
        )
        return [_run(r) for r in rows]


def _session(row: sqlite3.Row) -> Session:
    return Session(
        id=row["id"],
        run_id=row["run_id"],
        name=row["name"],
        agent=row["agent"],
        agent_session_id=row["agent_session_id"],
        created_at=row["created_at"],
        last_used_at=row["last_used_at"],
    )


class SessionsRepository:
    """Reads and writes sessions."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def create(
        self,
        session_id: str,
        run_id: str,
        name: str,
        agent: str,
        agent_session_id: str | None,
        at: str,
    ) -> None:
        """Record a new session."""
        self._conn.execute(
            "INSERT INTO sessions (id, run_id, name, agent, agent_session_id,"
            " created_at, last_used_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (session_id, run_id, name, agent, agent_session_id, at, at),
        )

    def memory(self, session_id: str) -> tuple[int, int, str]:
        """Read context use, the agent's reported window (0 if unknown) and the summary."""
        row = self._conn.execute(
            "SELECT context_tokens, context_window, summary FROM sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
        return row[0], row[1], row[2]

    def save_memory(self, session_id: str, tokens: int, window: int, summary: str) -> None:
        """Save bounded continuation context separately from the full transcript."""
        self._conn.execute(
            "UPDATE sessions SET context_tokens = ?, context_window = ?, summary = ? WHERE id = ?",
            (tokens, window, summary, session_id),
        )

    def history_summary(self, session_id: str) -> str:
        """Return openagent's summary of a session's compacted turns."""
        row = self._conn.execute(
            "SELECT history_summary FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        return str(row[0]) if row else ""

    def save_history_summary(self, session_id: str, summary: str) -> None:
        """Replace openagent's summary of a session's compacted turns."""
        self._conn.execute(
            "UPDATE sessions SET history_summary = ? WHERE id = ?", (summary, session_id)
        )

    def charge(
        self, session_id: str, *, prompts: int = 0, tokens: int = 0, usd: float = 0.0
    ) -> tuple[int, int, float]:
        """Update the owning run atomically, including parallel and correction turns."""
        row = self._conn.execute(
            """UPDATE runs SET prompt_count = prompt_count + ?,
                   reported_tokens = reported_tokens + ?, reported_usd = reported_usd + ?
               WHERE id = (SELECT run_id FROM sessions WHERE id = ?)
               RETURNING prompt_count, reported_tokens, reported_usd""",
            (prompts, tokens, usd, session_id),
        ).fetchone()
        return row[0], row[1], row[2]

    def set_agent_session_id(self, session_id: str, agent_session_id: str) -> None:
        """Store the agent's own ID for a session."""
        self._conn.execute(
            "UPDATE sessions SET agent_session_id = ? WHERE id = ?", (agent_session_id, session_id)
        )

    def touch(self, session_id: str, at: str) -> None:
        """Update when a session was last used."""
        self._conn.execute("UPDATE sessions SET last_used_at = ? WHERE id = ?", (at, session_id))

    def find(self, run_id: str, name: str) -> Session | None:
        """Return a run's session by name."""
        row = self._conn.execute(
            "SELECT * FROM sessions WHERE run_id = ? AND name = ?", (run_id, name)
        ).fetchone()
        return _session(row) if row else None

    def list_by_run(self, run_id: str) -> list[Session]:
        """Return every session of a run."""
        rows = self._conn.execute(
            "SELECT * FROM sessions WHERE run_id = ? ORDER BY created_at, name", (run_id,)
        )
        return [_session(r) for r in rows]


def _node_run(row: sqlite3.Row) -> NodeRun:
    return NodeRun(
        id=row["id"],
        run_id=row["run_id"],
        node_id=row["node_id"],
        attempt=row["attempt"],
        loop_round=row["loop_round"],
        agent=row["agent"],
        model=row["model"],
        effort=row["effort"],
        permissions=PermissionLevel(row["permissions"]) if row["permissions"] else None,
        session_id=row["session_id"],
        status=row["status"],
        output=json.loads(row["output_json"]) if row["output_json"] else None,
        usage=Usage(**json.loads(row["usage_json"])) if row["usage_json"] else None,
        error=row["error"],
        started_at=row["started_at"],
        ended_at=row["ended_at"],
        lane=row["lane"],
        commit_sha=row["commit_sha"],
    )


class NodeRunsRepository:
    """Reads and writes node runs."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def start(
        self,
        run_id: str,
        node_id: str,
        *,
        agent: str | None,
        model: str | None,
        effort: str | None,
        permissions: PermissionLevel | None,
        session_id: str | None,
        started_at: str,
        attempt: int = 1,
        loop_round: int = 0,
        lane: str | None = None,
    ) -> int:
        """Record a node as running and return its row id.

        A node run that is repeated after a resume replaces the earlier row
        with the same round and attempt.
        """
        cursor = self._conn.execute(
            """
            INSERT INTO node_runs (run_id, node_id, attempt, loop_round, agent, model, effort,
                                   permissions, session_id, status, started_at, lane)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', ?, ?)
            ON CONFLICT (run_id, node_id, loop_round, attempt) DO UPDATE SET
                agent = excluded.agent, model = excluded.model, effort = excluded.effort,
                permissions = excluded.permissions, session_id = excluded.session_id,
                status = 'running', started_at = excluded.started_at, lane = excluded.lane,
                output_json = NULL, usage_json = NULL, error = NULL, ended_at = NULL,
                commit_sha = NULL
            RETURNING id
            """,
            (
                run_id,
                node_id,
                attempt,
                loop_round,
                agent,
                model,
                effort,
                permissions.value if permissions else None,
                session_id,
                started_at,
                lane,
            ),
        )
        row = cursor.fetchone()
        if row is None:  # pragma: no cover - RETURNING always yields the row
            raise RuntimeError("node_runs insert returned no row id")
        return int(row[0])

    def finish(
        self,
        node_run_id: int,
        status: FinalStatus,
        ended_at: str,
        *,
        output: Any = None,
        usage: Usage | None = None,
        error: str | None = None,
    ) -> None:
        """Record how a node run ended."""
        self._conn.execute(
            "UPDATE node_runs SET status = ?, output_json = ?, usage_json = ?, error = ?,"
            " ended_at = ? WHERE id = ?",
            (
                status,
                _json_or_none(output),
                _json_or_none(asdict(usage) if usage else None),
                error,
                ended_at,
                node_run_id,
            ),
        )

    def set_commit(self, node_run_id: int, commit_sha: str) -> None:
        """Record the commit made after a node."""
        self._conn.execute(
            "UPDATE node_runs SET commit_sha = ? WHERE id = ?", (commit_sha, node_run_id)
        )

    def usage_by_agent(self) -> dict[str, dict[str, float]]:
        """Total reported usage per agent, over every run: prompts, tokens, cost."""
        totals: dict[str, dict[str, float]] = {}
        rows = self._conn.execute("SELECT agent, usage_json FROM node_runs WHERE agent IS NOT NULL")
        for row in rows:
            entry = totals.setdefault(
                row["agent"], {"prompts": 0, "input": 0, "output": 0, "cached": 0, "cost": 0.0}
            )
            entry["prompts"] += 1
            usage = json.loads(row["usage_json"]) if row["usage_json"] else {}
            entry["input"] += usage.get("input_tokens") or 0
            entry["output"] += usage.get("output_tokens") or 0
            entry["cached"] += usage.get("cache_read_tokens") or 0
            entry["cost"] += usage.get("cost_usd") or 0.0
        return totals

    def list_by_run(self, run_id: str) -> list[NodeRun]:
        """Return every node run of a run, in execution order."""
        rows = self._conn.execute("SELECT * FROM node_runs WHERE run_id = ? ORDER BY id", (run_id,))
        return [_node_run(row) for row in rows]
