"""The conversation history openagent keeps for each session."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Turn:
    """One request and the agent's answer."""

    id: int
    request: str
    answer: str
    tools: tuple[str, ...]
    tokens: int


class TurnsRepository:
    """Reads and writes conversation turns."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def add(
        self,
        session_id: str,
        request: str,
        answer: str,
        tools: tuple[str, ...],
        tokens: int,
        at: str,
    ) -> None:
        """Append a turn to a session's history."""
        self._conn.execute(
            "INSERT INTO turns (session_id, request, answer, tools_json, tokens, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (session_id, request, answer, json.dumps(list(tools)), tokens, at),
        )

    def active(self, session_id: str) -> list[Turn]:
        """Return the turns not yet folded into the summary, oldest first."""
        rows = self._conn.execute(
            "SELECT id, request, answer, tools_json, tokens FROM turns"
            " WHERE session_id = ? AND compacted = 0 ORDER BY id",
            (session_id,),
        )
        return [Turn(r[0], r[1], r[2], tuple(json.loads(r[3])), r[4]) for r in rows]

    def count(self, session_id: str) -> int:
        """Return how many turns a session has, compacted or not."""
        row = self._conn.execute(
            "SELECT COUNT(*) FROM turns WHERE session_id = ?", (session_id,)
        ).fetchone()
        return int(row[0])

    def mark_compacted(self, session_id: str, through_id: int) -> None:
        """Fold every turn up to ``through_id`` into the summary (they stay recorded)."""
        self._conn.execute(
            "UPDATE turns SET compacted = 1 WHERE session_id = ? AND id <= ?",
            (session_id, through_id),
        )

    def copy(self, source: str, target: str) -> None:
        """Give ``target`` the active history of ``source`` (continuing a session)."""
        self._conn.execute(
            "INSERT INTO turns (session_id, request, answer, tools_json, tokens, created_at)"
            " SELECT ?, request, answer, tools_json, tokens, created_at FROM turns"
            " WHERE session_id = ? AND compacted = 0 ORDER BY id",
            (target, source),
        )
