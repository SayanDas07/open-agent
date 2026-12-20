"""The ACP adapter with the shipped Fake ACP profile, against a fake ACP server."""

from __future__ import annotations

import asyncio
import contextlib
import json
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from src.adapters.acp_adapter import AcpAdapter
from src.adapters.base import (
    AgentEvent,
    DoneEvent,
    ErrorEvent,
    PermissionDeniedEvent,
    PermissionLevel,
    SessionEvent,
    SessionHandle,
    SessionOptions,
    TextEvent,
    ToolCallEvent,
    Usage,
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


@pytest.fixture
def server(tmp_path: Path) -> FakeServer:
    return FakeServer(tmp_path / "acp")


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


async def test_new_session_streams_text_tools_and_result(
    profiles: dict[str, Profile], server: FakeServer, tmp_path: Path
) -> None:
    server.configure(
        options=OPTIONS,
        script=[
            chunk("Hel"),
            chunk("lo"),
            {
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "t1",
                    "title": "read",
                    "kind": "read",
                }
            },
            {
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "t1",
                    "title": "read",
                    "kind": "read",
                }
            },
            chunk(" done"),
        ],
    )
    acp = adapter(profiles, server)
    session = await acp.start_session(opts(tmp_path, model="m2"))
    events = await collect(acp, session)
    assert events[0] == SessionEvent("ses_fake1")
    assert [e for e in events if isinstance(e, TextEvent)] == [
        TextEvent("Hello"),
        TextEvent(" done"),
    ]
    assert [e.title for e in events if isinstance(e, ToolCallEvent)] == ["read"]
    assert events[-1] == DoneEvent("end_turn", "Hello done", Usage(input_tokens=7, output_tokens=3))
    assert session.established and session.agent_session_id == "ses_fake1"
    configured = [
        m["params"] for m in server.received() if m.get("method") == "session/set_config_option"
    ]
    assert {"sessionId": "ses_fake1", "configId": "model", "value": "m2"} in configured
    assert {"sessionId": "ses_fake1", "configId": "mode", "value": "plan"} in configured


async def test_permission_requests_are_answered_by_tool_kind(
    profiles: dict[str, Profile], server: FakeServer, tmp_path: Path
) -> None:
    server.configure(
        script=[
            {"ask": {"toolCallId": "a", "title": "read notes", "kind": "read"}},
            {
                "ask": {
                    "toolCallId": "b",
                    "title": "rm -rf x",
                    "kind": "execute",
                    "rawInput": {"command": "rm"},
                }
            },
        ]
    )
    acp = adapter(profiles, server)
    events = await collect(acp, await acp.start_session(opts(tmp_path)))
    assert PermissionDeniedEvent("rm -rf x", {"command": "rm"}) in events
    answers = [m["result"]["outcome"] for m in server.received() if "result" in m]
    assert answers == [
        {"outcome": "selected", "optionId": "yes"},
        {"outcome": "selected", "optionId": "no"},
    ]


async def test_full_permissions_allow_everything(
    profiles: dict[str, Profile], server: FakeServer, tmp_path: Path
) -> None:
    server.configure(script=[{"ask": {"toolCallId": "b", "title": "shell", "kind": "execute"}}])
    acp = adapter(profiles, server)
    events = await collect(acp, await acp.start_session(opts(tmp_path, PermissionLevel.FULL)))
    assert not [e for e in events if isinstance(e, PermissionDeniedEvent)]
    answers = [m["result"]["outcome"]["optionId"] for m in server.received() if "result" in m]
    assert answers == ["yes"]


async def test_turn_ended_after_a_refusal_is_not_a_failure(
    profiles: dict[str, Profile], server: FakeServer, tmp_path: Path
) -> None:
    server.configure(
        stop="cancelled", script=[{"ask": {"toolCallId": "b", "title": "x", "kind": "edit"}}]
    )
    acp = adapter(profiles, server)
    events = await collect(acp, await acp.start_session(opts(tmp_path)))
    assert isinstance(events[-1], DoneEvent)
    assert events[-1].stop_reason == "permission_refused"


async def test_resume_loads_the_session_and_ignores_replayed_history(
    profiles: dict[str, Profile], server: FakeServer, tmp_path: Path
) -> None:
    server.configure(load=True, script=[chunk("new answer")])
    acp = adapter(profiles, server)
    session = await acp.resume("ses_old", opts(tmp_path))
    events = await collect(acp, session)
    assert TextEvent("OLD HISTORY") not in events
    assert events[-1] == DoneEvent("end_turn", "new answer", Usage(input_tokens=7, output_tokens=3))
    assert "session/load" in server.methods()
    assert "session/new" not in server.methods()


async def test_resume_without_load_support_fails_cleanly(
    profiles: dict[str, Profile], server: FakeServer, tmp_path: Path
) -> None:
    server.configure(load=False)
    acp = adapter(profiles, server)
    events = await collect(acp, await acp.resume("ses_old", opts(tmp_path)))
    assert events == [ErrorEvent("Fake ACP cannot continue a session")]


async def test_unknown_model_is_refused_with_choices(
    profiles: dict[str, Profile], server: FakeServer, tmp_path: Path
) -> None:
    acp = adapter(profiles, server)
    events = await collect(acp, await acp.start_session(opts(tmp_path, model="nope")))
    assert events[-1] == ErrorEvent("Fake ACP has no model 'nope'; available: m1, m2")


async def test_effort_without_an_effort_option_is_refused(
    profiles: dict[str, Profile], server: FakeServer, tmp_path: Path
) -> None:
    acp = adapter(profiles, server)
    events = await collect(acp, await acp.start_session(opts(tmp_path, effort="high")))
    assert events[-1] == ErrorEvent("Fake ACP offers no effort level setting (wanted 'high')")


async def test_crash_reports_stderr(
    profiles: dict[str, Profile], server: FakeServer, tmp_path: Path
) -> None:
    server.configure(exit=True)
    acp = adapter(profiles, server)
    events = await collect(acp, await acp.start_session(opts(tmp_path)))
    assert isinstance(events[-1], ErrorEvent)
    assert "crashed" in events[-1].message


async def test_cancel_sends_session_cancel(
    profiles: dict[str, Profile], server: FakeServer, tmp_path: Path
) -> None:
    server.configure(script=[chunk("working"), {"hang": True}])
    acp = adapter(profiles, server)
    session = await acp.start_session(opts(tmp_path))
    events: list[AgentEvent] = []
    async with contextlib.aclosing(acp.prompt(session, "hi")) as stream:
        async for event in stream:
            events.append(event)
            if isinstance(event, SessionEvent):
                asyncio.get_running_loop().call_later(
                    0.3, lambda: asyncio.ensure_future(acp.cancel(session))
                )
    assert events[-1] == ErrorEvent("cancelled", cancelled=True)
    assert "session/cancel" in server.methods()


async def test_missing_binary(profiles: dict[str, Profile], tmp_path: Path) -> None:
    acp = AcpAdapter(
        profiles["acpfake"],
        binary=None,
        env={"PATH": str(tmp_path)},
        probe_timeout=1,
        kill_grace=1,
    )
    events = await collect(acp, await acp.start_session(opts(tmp_path)))
    assert len(events) == 1 and "not found" in events[0].message  # type: ignore[union-attr]


def test_error_text_includes_the_detail_agents_put_in_data() -> None:
    from src.adapters.jsonrpc import error_text

    nested = '{"type":"error","error":{"message":"model x is not supported"}}'
    assert error_text({"message": "Internal error", "data": {"message": nested}}) == (
        "Internal error: model x is not supported"
    )
    assert error_text({"message": "Bad", "data": "more detail"}) == "Bad: more detail"
    assert error_text({"message": "Plain"}) == "Plain"


async def test_destructive_request_needs_a_one_time_answer(
    profiles: dict[str, Profile], server: FakeServer, tmp_path: Path
) -> None:
    server.configure(script=[{"ask": {"toolCallId": "del", "kind": "delete", "title": "x"}}])
    questions: list[str] = []

    async def decline(prompt: str) -> bool:
        questions.append(prompt)
        return False

    acp = adapter(profiles, server)
    session = await acp.start_session(
        opts(tmp_path, PermissionLevel.EDIT, confirm=decline, confirm_kinds=("delete",))
    )
    events = await collect(acp, session)
    assert "delete" in questions[0] and PermissionDeniedEvent("x") in events
    assert any(
        m.get("result", {}).get("outcome", {}).get("optionId") == "no" for m in server.received()
    )


async def test_worker_receives_only_requested_tool_schemas(
    profiles: dict[str, Profile], server: FakeServer, tmp_path: Path
) -> None:
    acp = adapter(profiles, server)
    session = await acp.start_session(
        opts(tmp_path, tools=("search_lines",), tool_capture_chars=1024)
    )
    await collect(acp, session)
    new = next(m for m in server.received() if m.get("method") == "session/new")
    (config,) = new["params"]["mcpServers"]
    proc = await asyncio.create_subprocess_exec(
        config["command"],
        *config["args"],
        cwd=tmp_path,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    out, _ = await proc.communicate(b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n')
    (tool,) = json.loads(out)["result"]["tools"]
    assert tool["name"] == "search_lines"
    assert tool["inputSchema"]["additionalProperties"] is False


async def test_full_level_never_asks(
    profiles: dict[str, Profile], server: FakeServer, tmp_path: Path
) -> None:
    server.configure(script=[{"ask": {"toolCallId": "x", "kind": "execute", "title": "rm"}}])
    asked: list[str] = []

    async def record(prompt: str) -> bool:
        asked.append(prompt)
        return False

    acp = adapter(profiles, server)
    session = await acp.start_session(opts(tmp_path, PermissionLevel.FULL, confirm=record))
    events = await collect(acp, session)
    assert asked == []
    assert not [e for e in events if isinstance(e, PermissionDeniedEvent)]


@pytest.mark.parametrize(
    ("level", "denied"),
    [(PermissionLevel.READ, True), (PermissionLevel.EDIT, True), (PermissionLevel.FULL, False)],
)
async def test_a_request_without_a_kind_is_allowed_only_at_full(
    profiles: dict[str, Profile],
    server: FakeServer,
    tmp_path: Path,
    level: PermissionLevel,
    denied: bool,
) -> None:
    server.configure(script=[{"ask": {"toolCallId": "x", "title": "mystery"}}])
    acp = adapter(profiles, server)
    events = await collect(acp, await acp.start_session(opts(tmp_path, level)))
    assert (PermissionDeniedEvent("mystery") in events) is denied


async def test_kind_needing_an_answer_is_refused_without_one(
    profiles: dict[str, Profile], server: FakeServer, tmp_path: Path
) -> None:
    server.configure(script=[{"ask": {"toolCallId": "x", "kind": "execute", "title": "ls"}}])
    acp = adapter(profiles, server)
    session = await acp.start_session(
        opts(tmp_path, PermissionLevel.FULL, confirm_kinds=("execute",))
    )
    events = await collect(acp, session)
    assert PermissionDeniedEvent("ls") in events


async def test_context_use_and_agent_commands_become_events(
    profiles: dict[str, Profile], server: FakeServer, tmp_path: Path
) -> None:
    from src.adapters.base import AgentCommandsEvent, ContextEvent

    server.configure(
        script=[
            {"update": {"sessionUpdate": "usage_update", "used": 900, "size": 2000}},
            {
                "update": {
                    "sessionUpdate": "available_commands_update",
                    "availableCommands": [{"name": "compact"}, {"name": "review"}, {"x": 1}],
                }
            },
        ]
    )
    acp = adapter(profiles, server)
    events = await collect(acp, await acp.start_session(opts(tmp_path)))
    assert ContextEvent(900, 2000) in events
    assert AgentCommandsEvent(("compact", "review")) in events


async def test_a_kind_to_confirm_is_allowed_when_you_say_yes(
    profiles: dict[str, Profile], server: FakeServer, tmp_path: Path
) -> None:
    # execute is not among the edit level's allowed kinds; asking makes it your call.
    server.configure(script=[{"ask": {"toolCallId": "x", "kind": "execute", "title": "touch f"}}])

    async def yes(_prompt: str) -> bool:
        return True

    acp = adapter(profiles, server)
    session = await acp.start_session(
        opts(tmp_path, PermissionLevel.EDIT, confirm=yes, confirm_kinds=("execute",))
    )
    events = await collect(acp, session)
    assert not [e for e in events if isinstance(e, PermissionDeniedEvent)]
    answers = [m["result"]["outcome"].get("optionId") for m in server.received() if "result" in m]
    assert answers == ["yes"]


async def test_kind_from_the_tool_call_notification_is_used_when_the_request_omits_it(
    profiles: dict[str, Profile], server: FakeServer, tmp_path: Path
) -> None:
    server.configure(
        script=[
            {
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "t9",
                    "title": "touch f",
                    "kind": "execute",
                }
            },
            {"ask": {"toolCallId": "t9", "title": "touch f"}},
        ]
    )
    asked: list[str] = []

    async def no(prompt: str) -> bool:
        asked.append(prompt)
        return False

    acp = adapter(profiles, server)
    session = await acp.start_session(
        opts(tmp_path, PermissionLevel.EDIT, confirm=no, confirm_kinds=("execute",))
    )
    events = await collect(acp, session)
    assert asked and asked[0].startswith("Allow execute")
    assert PermissionDeniedEvent("touch f") in events
