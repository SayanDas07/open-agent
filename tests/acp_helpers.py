"""Helpers for tests that talk to the fake ACP server."""

from __future__ import annotations

import contextlib
import json
import stat
import sys
from pathlib import Path
from typing import Any

from src.adapters.acp_adapter import AcpAdapter
from src.adapters.base import (
    AgentEvent,
    PermissionLevel,
    SessionHandle,
    SessionOptions,
)
from src.adapters.profile import Profile

FAKE_SERVER = Path(__file__).with_name("fake_acp_agent.py")


OPTIONS = [
    {
        "id": "model",
        "category": "model",
        "type": "select",
        "currentValue": "m1",
        "options": [{"value": "m1"}, {"value": "m2"}],
    },
    {
        "id": "mode",
        "category": "mode",
        "type": "select",
        "currentValue": "build",
        "options": [{"value": "build"}, {"value": "plan"}],
    },
]


class FakeServer:
    def __init__(self, root: Path) -> None:
        self.root = root
        (root / "bin").mkdir(parents=True)
        script = root / "bin" / "acpfake"
        script.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_SERVER} {root / 'spec.json'}\n")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        self.configure()

    def configure(self, **spec: Any) -> None:
        (self.root / "spec.json").write_text(json.dumps({"options": OPTIONS, **spec}))

    @property
    def env(self) -> dict[str, str]:
        return {"PATH": f"{self.root / 'bin'}:/usr/bin:/bin"}

    def received(self) -> list[dict[str, Any]]:
        path = self.root / "record.json"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def methods(self) -> list[str]:
        return [m["method"] for m in self.received() if "method" in m]


def adapter(profiles: dict[str, Profile], server: FakeServer, grace: float = 2.0) -> AcpAdapter:
    return AcpAdapter(
        profiles["acpfake"], binary=None, env=server.env, probe_timeout=5.0, kill_grace=grace
    )


def opts(
    tmp_path: Path, level: PermissionLevel = PermissionLevel.READ, **extra: Any
) -> SessionOptions:
    return SessionOptions(tmp_path, level, **extra)


async def collect(acp: AcpAdapter, session: SessionHandle, text: str = "hi") -> list[AgentEvent]:
    async with contextlib.aclosing(acp.prompt(session, text)) as events:
        return [event async for event in events]


def chunk(text: str) -> dict[str, Any]:
    return {
        "update": {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": text},
        }
    }
