"""SQLite connection setup and schema migration."""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator, Sequence
from pathlib import Path

from src.store.migrations import MIGRATIONS, Migration


class SchemaTooNewError(RuntimeError):
    """The database was written by a newer openagent."""


def connect(path: Path | str, busy_timeout: float) -> sqlite3.Connection:
    """Open (creating if needed) the state database and migrate it.

    The connection is in autocommit mode; use :func:`transaction` for atomic
    multi-statement writes. ``busy_timeout`` is in seconds.
    """
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Prompts and outputs live here. SQLite gives its -wal/-shm files the
        # database file's mode, so creating it 0600 covers all three.
        Path(path).touch(mode=0o600, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout * 1000)}")
    migrate(conn)
    return conn


@contextlib.contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """Run the enclosed statements atomically (rolled back on any exception)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def schema_version(conn: sqlite3.Connection) -> int:
    """Return the applied schema version."""
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def migrate(conn: sqlite3.Connection, migrations: Sequence[Migration] = MIGRATIONS) -> None:
    """Apply every migration newer than the database, each in its own transaction.

    Raises
    ------
    SchemaTooNewError
        If the database is newer than this version of openagent understands.
    """
    current = schema_version(conn)
    latest = migrations[-1].version if migrations else 0
    if current > latest:
        raise SchemaTooNewError(
            f"database schema version {current} is newer than this openagent supports "
            f"({latest}); upgrade openagent"
        )
    for migration in migrations:
        if migration.version <= current:
            continue
        # executescript runs outside the connection's own transaction handling,
        # so BEGIN/COMMIT are part of the script itself.
        try:
            conn.executescript(
                f"BEGIN;\n{migration.sql}\nPRAGMA user_version = {int(migration.version)};\nCOMMIT;"
            )
        except sqlite3.Error:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
