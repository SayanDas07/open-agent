"""Limits stop runaway work, and work that may have changed files is never repeated."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from src.adapters.base import (
    AgentEvent,
    DoneEvent,
    ErrorEvent,
    PermissionLevel,
    TextEvent,
    ToolCallEvent,
    Usage,
)
from src.adapters.profile import Profile
from src.store.store import Store
from tests.acp_helpers import FakeServer, adapter, collect, opts
from tests.engine_helpers import LINEAR, LOOP, REVIEW, Env, Human, builds_on, writes
from tests.exec_helpers import request, service
from tests.fakes import FakeAdapter


async def test_loop_limit_fails_the_run(env: Env) -> None:
    agent = FakeAdapter("alpha", script=builds_on(99))
    outcome = await env.run(
        env.service(agent), LOOP.replace("LIMIT", "2").replace("ON_MAX", "fail")
    )
    assert outcome.status == "failed"
    assert outcome.error == "loop test -> build reached its max of 2"
    assert len(agent.prompts) == 3


@pytest.mark.parametrize(
    ("config", "error", "expected_calls"),
    [
        ({"max_turns": 1}, "turn budget", 1),
        ({"max_reported_tokens": 3}, "token budget", 2),
        ({"max_reported_cost_usd": 0.5}, "spend budget", 2),
    ],
)
async def test_schema_repairs_share_run_budget(
    env: Env, config: dict[str, int | float], error: str, expected_calls: int
) -> None:
    from src.adapters.base import Usage

    env.settings = env.settings.model_copy(
        update={"harness": env.settings.harness.model_copy(update=config)}
    )
    replies = iter(["bad", '{"verdict":"pass"}'])
    usage = Usage(input_tokens=1, output_tokens=1, cost_usd=0.3)
    agent = FakeAdapter("alpha", script=lambda *_: [DoneEvent("end_turn", next(replies), usage)])
    service = env.service(agent)
    result = await env.run(service, REVIEW)
    assert result.status == "failed" and error in (result.error or "")
    resumed = await service.resume(
        result.run_id, human=Human(), emit=lambda *_: None, stop=asyncio.Event(), warn=None
    )
    assert resumed.status == "failed" and error in (resumed.error or "")
    assert len(agent.prompts) == expected_calls


async def test_workflow_deadline_stops_slow_agent(env: Env) -> None:
    env.settings = env.settings.model_copy(
        update={"harness": env.settings.harness.model_copy(update={"max_runtime": 0.1})}
    )
    result = await env.run(env.service(FakeAdapter("alpha", delay=3)), REVIEW)
    assert result.status == "failed" and "time budget" in (result.error or "")


async def test_node_budget_preserves_pending_work_for_resume(env: Env) -> None:
    original = env.settings
    env.settings = original.model_copy(
        update={"harness": original.harness.model_copy(update={"max_node_starts": 1})}
    )
    agent = FakeAdapter("alpha", script=writes("feature.txt"))
    result = await env.run(env.service(agent), LINEAR, {"task": "x"})
    assert result.status == "failed" and "node budget" in (result.error or "")
    env.settings = original
    resumed = await env.service(agent).resume(
        result.run_id, human=Human(), emit=lambda *_: None, stop=asyncio.Event(), warn=None
    )
    assert resumed.status == "succeeded"
    assert len(agent.prompts) == 1


async def test_repeat_limit_ignores_key_order_and_keeps_evidence(
    store: Store, tmp_path: Path
) -> None:
    script: list[AgentEvent] = [
        ToolCallEvent("read", {"path": "x", "line": 1}),
        ToolCallEvent("read", {"line": 1, "path": "x"}),
        DoneEvent("end_turn", "too late"),
    ]
    adapter = FakeAdapter("alpha", script=lambda *_: script)
    runner = service(adapter, store, tmp_path, "repeat_limit = 2")
    result = await runner.execute(request(tmp_path))
    assert result.status == "failed" and "identical" in (result.error or "")
    assert "too late" not in (result.run_dir / "events.jsonl").read_text()


async def test_limit_preserves_full_transcript_and_bounds_callback(
    store: Store, tmp_path: Path
) -> None:
    text = "x" * 6000 + "evidence"
    script: list[AgentEvent] = [
        ToolCallEvent("read", {"path": text}),
        TextEvent(text),
        DoneEvent("end_turn", text),
    ]
    adapter = FakeAdapter("alpha", script=lambda *_: script)
    runner = service(adapter, store, tmp_path, "capture_chars = 1024")
    seen: list[AgentEvent] = []
    result = await runner.execute(request(tmp_path), on_event=seen.append)
    assert "truncated" in (result.output or "") and "evidence" not in str(seen)
    assert text in (result.run_dir / "events.jsonl").read_text()


@pytest.mark.parametrize(("level", "worked"), [("read", False), ("read", True), ("edit", False)])
async def test_transient_retries_only_before_read_only_work(
    level: str, worked: bool, store: Store, tmp_path: Path
) -> None:
    initial: list[AgentEvent] = [TextEvent("partial")] if worked else []
    initial.append(ErrorEvent("rate limited", retryable=True))
    final: list[AgentEvent] = [DoneEvent("end_turn", "ok")]
    scripts = iter([initial, final])
    adapter = FakeAdapter("alpha", script=lambda *_: next(scripts))
    runner = service(adapter, store, tmp_path, 'retry_backoff = "1ms"')
    result = await runner.execute(request(tmp_path, permissions=PermissionLevel(level)))
    if worked or level == "edit":
        assert len(adapter.prompts) == 1 and result.status == "failed"
    else:
        assert result.output == "ok" and len(adapter.prompts) == 2


async def test_zero_budgets_mean_no_limit(store: Store, tmp_path: Path) -> None:
    event = DoneEvent("end_turn", "ok", Usage(input_tokens=10_000_000, cost_usd=999.0))
    adapter = FakeAdapter("alpha", script=lambda *_: [event])
    result = await service(adapter, store, tmp_path, "").execute(request(tmp_path))
    assert result.status == "succeeded"


def announced_then_started(commands: list[str]) -> list[dict[str, Any]]:
    """Tool calls as some agents send them: a blank announcement, then the real input."""
    ids = [f"t{i}" for i in range(len(commands))]
    blank: dict[str, Any] = {"kind": "execute", "title": "shell", "rawInput": {"cwd": "/w"}}
    return [
        {"update": {"sessionUpdate": "tool_call", "toolCallId": i, "status": "pending", **blank}}
        for i in ids
    ] + [
        {
            "update": {
                "sessionUpdate": "tool_call_update",
                "toolCallId": i,
                "status": "in_progress",
                "title": command,
                "rawInput": {"command": command, "cwd": "/w"},
            }
        }
        for i, command in zip(ids, commands, strict=True)
    ]


@pytest.mark.parametrize(
    ("commands", "status"),
    [([f"cat file{i}" for i in range(6)], "succeeded"), (["ls"] * 6, "failed")],
)
async def test_only_the_real_input_of_a_tool_call_counts_as_a_repeat(
    profiles: dict[str, Profile],
    server: FakeServer,
    store: Store,
    tmp_path: Path,
    commands: list[str],
    status: str,
) -> None:
    server.configure(script=announced_then_started(commands))
    acp = adapter(profiles, server)
    result = await service(acp, store, tmp_path, "").execute(request(tmp_path, agent="acpfake"))
    assert result.status == status, result.error
    assert status == "succeeded" or "repeated identical" in (result.error or "")


async def test_a_tool_call_that_never_starts_is_still_reported(
    profiles: dict[str, Profile], server: FakeServer, tmp_path: Path
) -> None:
    server.configure(script=announced_then_started(["ls"])[:1])
    acp = adapter(profiles, server)
    events = await collect(acp, await acp.start_session(opts(tmp_path)))
    assert ToolCallEvent("shell", {"cwd": "/w"}) in events
