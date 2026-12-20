"""Schema migrations and repositories."""

from __future__ import annotations

import contextlib
import sqlite3
import stat
from pathlib import Path

import pytest

from src.adapters.base import (
    AgentCapabilities,
    AuthOk,
    AuthUnknown,
    ModelInfo,
    PermissionLevel,
    Usage,
)
from src.store.agents import CachedAgent, NotInstalled
from src.store.database import SchemaTooNewError, connect, migrate, schema_version
from src.store.migrations import MIGRATIONS, Migration
from src.store.store import Store

CAPS = AgentCapabilities(session_resume=True, effort_control=True)


def test_fresh_database_is_fully_migrated(tmp_path: Path) -> None:
    conn = connect(tmp_path / "state.db", 5.0)
    assert schema_version(conn) == MIGRATIONS[-1].version
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"agents", "runs", "sessions", "node_runs"} <= tables
    conn.close()


def test_database_file_is_private(tmp_path: Path) -> None:
    connect(tmp_path / "state.db", 5.0).close()
    assert stat.S_IMODE((tmp_path / "state.db").stat().st_mode) == 0o600


def test_migrate_is_idempotent(tmp_path: Path) -> None:
    with contextlib.closing(connect(tmp_path / "state.db", 5.0)) as conn:
        migrate(conn)
        assert schema_version(conn) == MIGRATIONS[-1].version


def test_newer_schema_is_refused(tmp_path: Path) -> None:
    with contextlib.closing(connect(tmp_path / "state.db", 5.0)) as conn:
        conn.execute("PRAGMA user_version = 999")
        with pytest.raises(SchemaTooNewError):
            migrate(conn)


def test_failed_migration_rolls_back(tmp_path: Path) -> None:
    with contextlib.closing(sqlite3.connect(tmp_path / "x.db", isolation_level=None)) as conn:
        broken = (
            Migration(1, "ok", "CREATE TABLE a (x);"),
            Migration(2, "bad", "CREATE TABLE b (;"),
        )
        with pytest.raises(sqlite3.Error):
            migrate(conn, broken)
        assert schema_version(conn) == 1
        assert not conn.in_transaction


def test_agents_roundtrip(store: Store) -> None:
    agent = CachedAgent(
        id="alpha",
        binary_path="/bin/alpha",
        version="1.2.3",
        auth=AuthOk("alpha.ai"),
        capabilities=CAPS,
        models=(ModelInfo("large", description="d"), ModelInfo("x", efforts=("high",))),
        efforts=("low", "xhigh"),
        efforts_source="live",
        checked_at="2026-01-01T00:00:00.000+00:00",
    )
    store.agents.upsert(agent)
    assert store.agents.get("alpha") == agent
    updated = CachedAgent(
        id="alpha",
        binary_path=None,
        version=None,
        auth=NotInstalled(),
        capabilities=None,
        models=(),
        efforts=(),
        efforts_source=None,
        checked_at="2026-01-02T00:00:00.000+00:00",
    )
    store.agents.upsert(updated)
    assert store.agents.list() == [updated]


def test_unknown_auth_keeps_reason(store: Store) -> None:
    agent = CachedAgent("a", "/x", None, AuthUnknown("timed out"), CAPS, (), (), "profile", "t")
    store.agents.upsert(agent)
    assert store.agents.get("a") == agent


def test_run_session_and_node_run_lifecycle(store: Store) -> None:
    with store.transaction():
        store.runs.create("r1", {"prompt": "hi"}, "/work", "t0")
        store.sessions.create("s1", "r1", "main", "alpha", None, "t0")
        node_run_id = store.node_runs.start(
            "r1",
            "main",
            agent="alpha",
            model="large",
            effort="xhigh",
            permissions=PermissionLevel.READ,
            session_id="s1",
            started_at="t0",
        )
    store.sessions.set_agent_session_id("s1", "abc")
    store.node_runs.finish(
        node_run_id, "succeeded", "t1", output={"text": "ok"}, usage=Usage(input_tokens=3)
    )
    store.sessions.touch("s1", "t1")
    store.runs.finish("r1", "succeeded", "t1")

    run = store.runs.get("r1")
    assert run is not None
    assert (run.status, run.input, run.ended_at) == ("succeeded", {"prompt": "hi"}, "t1")
    session = store.sessions.find("r1", "main")
    assert session is not None
    assert (session.agent_session_id, session.last_used_at) == ("abc", "t1")
    (node,) = store.node_runs.list_by_run("r1")
    assert node.effort == "xhigh"
    assert node.output == {"text": "ok"}
    assert node.usage == Usage(input_tokens=3)


def test_constraints_are_enforced(store: Store) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        store.sessions.create("s1", "missing-run", "main", "alpha", None, "t0")
    store.runs.create("r1", {}, "/w", "t0")
    store.sessions.create("s1", "r1", "main", "alpha", None, "t0")
    with pytest.raises(sqlite3.IntegrityError):
        store.sessions.create("s2", "r1", "main", "alpha", None, "t0")  # duplicate name


def test_transaction_rolls_back_on_error(store: Store) -> None:
    def create_then_fail() -> None:
        with store.transaction():
            store.runs.create("r1", {}, "/w", "t0")
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        create_then_fail()
    assert store.runs.get("r1") is None
