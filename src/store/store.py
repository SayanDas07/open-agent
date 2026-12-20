"""The state database and its repositories, behind one object."""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator
from pathlib import Path

from src.store.agents import AgentsRepository
from src.store.database import connect, transaction
from src.store.runs import NodeRunsRepository, RunsRepository, SessionsRepository
from src.store.turns import TurnsRepository


class Store:
    """Owns the SQLite connection and exposes one repository per table group."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self.agents = AgentsRepository(conn)
        self.runs = RunsRepository(conn)
        self.sessions = SessionsRepository(conn)
        self.node_runs = NodeRunsRepository(conn)
        self.turns = TurnsRepository(conn)

    @classmethod
    def open(cls, path: Path | str, busy_timeout: float) -> Store:
        """Open (creating and migrating if needed) the database at ``path``."""
        return cls(connect(path, busy_timeout))

    @contextlib.contextmanager
    def transaction(self) -> Iterator[None]:
        """Group writes atomically."""
        with transaction(self._conn):
            yield

    def close(self) -> None:
        """Close the connection."""
        self._conn.close()
