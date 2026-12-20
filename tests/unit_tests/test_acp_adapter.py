"""The ACP adapter against a fake ACP server."""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path

from src.adapters.acp_adapter import AcpAdapter
from src.adapters.base import (
    AgentEvent,
    DoneEvent,
    ErrorEvent,
    SessionEvent,
    TextEvent,
    ToolCallEvent,
    Usage,
)
from src.adapters.profile import Profile
from tests.acp_helpers import OPTIONS, FakeServer, adapter, chunk, collect, opts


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
