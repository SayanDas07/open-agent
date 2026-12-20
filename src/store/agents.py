"""Repository for the discovery cache (``agents`` table)."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from src.adapters.base import (
    AgentCapabilities,
    AuthLoggedOut,
    AuthOk,
    AuthStatus,
    AuthUnknown,
    ModelInfo,
    Source,
)


@dataclass(frozen=True, slots=True)
class NotInstalled:
    """The agent's binary was not found."""

    state: Literal["not_installed"] = field(default="not_installed", init=False)


CachedAuth = AuthStatus | NotInstalled


@dataclass(frozen=True, slots=True)
class CachedAgent:
    """One discovery result, as cached."""

    id: str
    binary_path: str | None
    version: str | None
    auth: CachedAuth
    capabilities: AgentCapabilities | None
    models: tuple[ModelInfo, ...]
    efforts: tuple[str, ...]
    efforts_source: Source | None
    checked_at: str

    @property
    def installed(self) -> bool:
        """Whether the binary was found."""
        return self.binary_path is not None


def _auth_detail(auth: CachedAuth) -> str | None:
    match auth:
        case AuthOk(method=method):
            return method
        case AuthUnknown(reason=reason):
            return reason
        case _:
            return None


def _auth_from_row(state: str, detail: str | None) -> CachedAuth:
    match state:
        case "ok":
            return AuthOk(detail)
        case "logged_out":
            return AuthLoggedOut()
        case "not_installed":
            return NotInstalled()
        case _:
            return AuthUnknown(detail or "unknown")


def _model_to_json(model: ModelInfo) -> dict[str, Any]:
    return asdict(model)


def _model_from_json(data: dict[str, Any]) -> ModelInfo:
    efforts = data.get("efforts")
    return ModelInfo(
        id=data["id"],
        efforts=tuple(efforts) if efforts is not None else None,
        source=data.get("source", "profile"),
        description=data.get("description"),
    )


def _from_row(row: sqlite3.Row) -> CachedAgent:
    caps = row["caps_json"]
    return CachedAgent(
        id=row["id"],
        binary_path=row["binary_path"],
        version=row["version"],
        auth=_auth_from_row(row["auth_state"], row["auth_detail"]),
        capabilities=AgentCapabilities(**json.loads(caps)) if caps else None,
        models=tuple(_model_from_json(m) for m in json.loads(row["models_json"])),
        efforts=tuple(json.loads(row["efforts_json"])),
        efforts_source=row["efforts_source"],
        checked_at=row["checked_at"],
    )


class AgentsRepository:
    """Reads and writes cached discovery results."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def upsert(self, agent: CachedAgent) -> None:
        """Insert or replace the cached result for ``agent.id``."""
        self._conn.execute(
            """
            INSERT INTO agents (id, binary_path, version, auth_state, auth_detail,
                                caps_json, models_json, efforts_json, efforts_source, checked_at)
            VALUES (:id, :binary_path, :version, :auth_state, :auth_detail,
                    :caps_json, :models_json, :efforts_json, :efforts_source, :checked_at)
            ON CONFLICT (id) DO UPDATE SET
                binary_path = excluded.binary_path, version = excluded.version,
                auth_state = excluded.auth_state, auth_detail = excluded.auth_detail,
                caps_json = excluded.caps_json, models_json = excluded.models_json,
                efforts_json = excluded.efforts_json, efforts_source = excluded.efforts_source,
                checked_at = excluded.checked_at
            """,
            {
                "id": agent.id,
                "binary_path": agent.binary_path,
                "version": agent.version,
                "auth_state": agent.auth.state,
                "auth_detail": _auth_detail(agent.auth),
                "caps_json": json.dumps(asdict(agent.capabilities)) if agent.capabilities else None,
                "models_json": json.dumps([_model_to_json(m) for m in agent.models]),
                "efforts_json": json.dumps(list(agent.efforts)),
                "efforts_source": agent.efforts_source,
                "checked_at": agent.checked_at,
            },
        )

    def delete(self, agent_id: str) -> None:
        """Forget the cached result for ``agent_id``."""
        self._conn.execute("DELETE FROM agents WHERE id = ?", (agent_id,))

    def get(self, agent_id: str) -> CachedAgent | None:
        """Return the cached result for one agent."""
        row = self._conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
        return _from_row(row) if row else None

    def list(self) -> list[CachedAgent]:
        """Return every cached result, ordered by id."""
        return [_from_row(r) for r in self._conn.execute("SELECT * FROM agents ORDER BY id")]
