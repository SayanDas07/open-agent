"""What an agent may do at each permission level, and when you are asked."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.adapters.base import (
    DoneEvent,
    PermissionDeniedEvent,
    PermissionLevel,
)
from src.adapters.profile import Profile
from tests.acp_helpers import FakeServer, adapter, collect, opts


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
