"""Single-node runs end to end, with the fake adapter."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from src.adapters.base import (
    AdapterRegistry,
    AgentEvent,
    AuthLoggedOut,
    AuthUnknown,
    DoneEvent,
    ErrorEvent,
    PermissionLevel,
    SessionHandle,
    TextEvent,
)
from src.config.settings import parse_settings
from src.discovery.service import DiscoveryService
from src.harness.exec_service import ExecRequest, ExecService, SessionRef
from src.store.store import Store
from src.utils.errors import UserError
from tests.fakes import FakeAdapter, request_of

DEFAULTS = parse_settings("", "test")


def request(tmp_path: Path, **overrides: object) -> ExecRequest:
    base: dict[str, object] = {
        "agent": "alpha",
        "prompt": "hello",
        "cwd": tmp_path,
        "permissions": PermissionLevel.READ,
        "timeout": 30.0,
        "session_name": "main",
    }
    base.update(overrides)
    return ExecRequest(**base)  # type: ignore[arg-type]


def service_for(adapter: FakeAdapter, store: Store, tmp_path: Path) -> ExecService:
    registry = {adapter.id: adapter}
    return ExecService(
        registry, DiscoveryService(registry, store, DEFAULTS), store, tmp_path / "runs"
    )


async def test_successful_run_is_recorded(
    exec_service: ExecService, store: Store, tmp_path: Path, fake_adapter: FakeAdapter
) -> None:
    seen: list[AgentEvent] = []
    result = await exec_service.execute(
        request(tmp_path, model="fake-model", effort="turbo"), on_event=seen.append
    )

    assert result.status == "succeeded"
    assert result.output == "echo: hello"
    assert result.agent_session_id is not None
    assert isinstance(seen[-1], DoneEvent)
    assert fake_adapter.prompts[0].session.options.effort == "turbo"

    run = store.runs.get(result.run_id)
    assert run is not None
    assert run.status == "succeeded"
    session = store.sessions.find(result.run_id, "main")
    assert session is not None
    assert session.agent_session_id == result.agent_session_id
    (node,) = store.node_runs.list_by_run(result.run_id)
    assert (node.status, node.model, node.effort) == ("succeeded", "fake-model", "turbo")
    assert node.output == {"text": "echo: hello"}

    events = [
        json.loads(line) for line in (result.run_dir / "events.jsonl").read_text().splitlines()
    ]
    assert [e["type"] for e in events] == [
        "node_started",
        "session",
        "text",
        "done",
        "node_finished",
    ]
    assert (result.run_dir / "artifacts" / "main" / "result.md").read_text() == "echo: hello"
    assert (result.run_dir / "raw" / "main-1.log").exists()


async def test_continue_session_carries_openagents_history(
    exec_service: ExecService, store: Store, tmp_path: Path, fake_adapter: FakeAdapter
) -> None:
    first = await exec_service.execute(request(tmp_path, session_name="planner"))
    second = await exec_service.execute(
        request(tmp_path, prompt="again", continue_session=SessionRef(first.run_id, "planner"))
    )
    # A fresh agent session, fed with the history openagent kept.
    assert second.agent_session_id != first.agent_session_id
    sent = fake_adapter.prompts[1].text
    assert request_of(sent) == "again"
    assert "<request>\nhello\n</request>" in sent
    session = store.sessions.find(second.run_id, "main")
    assert session is not None and len(store.turns.active(session.id)) == 2


async def test_with_agent_memory_continue_resumes_the_agents_session(
    registry: AdapterRegistry,
    discovery: DiscoveryService,
    store: Store,
    tmp_path: Path,
    fake_adapter: FakeAdapter,
) -> None:
    harness = parse_settings('[harness]\nmemory = "agent"', "test").harness
    service = ExecService(registry, discovery, store, tmp_path / "runs", harness=harness)
    first = await service.execute(request(tmp_path, session_name="planner"))
    second = await service.execute(
        request(tmp_path, prompt="again", continue_session=SessionRef(first.run_id, "planner"))
    )
    assert second.agent_session_id == first.agent_session_id
    assert fake_adapter.prompts[1].session.established
    assert fake_adapter.prompts[1].text == "again"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"agent": "nope"}, "unknown agent"),
        ({"prompt": "   "}, "prompt is empty"),
        ({"session_name": "bad name"}, "invalid session name"),
        ({"session_name": "main\n"}, "invalid session name"),
        ({"model": "model-9"}, 'no model "model-9"'),
        ({"effort": "max"}, 'effort "max" is not supported'),
        ({"model": "fake-small", "effort": "high"}, 'model "fake-small"'),
        ({"continue_session": SessionRef("r-missing", "main")}, 'no run "r-missing"'),
    ],
)
async def test_preflight_rejects_bad_requests(
    exec_service: ExecService,
    store: Store,
    tmp_path: Path,
    overrides: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(UserError, match=message):
        await exec_service.execute(request(tmp_path, **overrides))
    assert not (tmp_path / "data" / "runs").exists()  # nothing was created


async def test_missing_working_directory(exec_service: ExecService, tmp_path: Path) -> None:
    with pytest.raises(UserError, match="does not exist"):
        await exec_service.execute(request(tmp_path, cwd=tmp_path / "missing"))


async def test_not_installed_agent(store: Store, tmp_path: Path) -> None:
    service = service_for(FakeAdapter("alpha", installed=False), store, tmp_path)
    with pytest.raises(UserError, match="not installed"):
        await service.execute(request(tmp_path))


async def test_logged_out_agent_shows_login_hint(store: Store, tmp_path: Path) -> None:
    service = service_for(
        FakeAdapter("alpha", info_overrides={"auth": AuthLoggedOut()}), store, tmp_path
    )
    with pytest.raises(UserError, match="fake login"):
        await service.execute(request(tmp_path))


async def test_unknown_auth_warns_but_runs(store: Store, tmp_path: Path) -> None:
    adapter = FakeAdapter("alpha", info_overrides={"auth": AuthUnknown("no idea")})
    warnings: list[str] = []
    result = await service_for(adapter, store, tmp_path).execute(
        request(tmp_path), warn=warnings.append
    )
    assert result.status == "succeeded"
    assert "no idea" in warnings[0]


async def test_another_agent_continues_openagents_history(store: Store, tmp_path: Path) -> None:
    a, b = FakeAdapter("a"), FakeAdapter("b")
    registry = {"a": a, "b": b}
    service = ExecService(
        registry, DiscoveryService(registry, store, DEFAULTS), store, tmp_path / "runs"
    )
    first = await service.execute(request(tmp_path, agent="a"))
    second = await service.execute(
        request(tmp_path, agent="b", continue_session=SessionRef(first.run_id, "main"))
    )
    assert second.status == "succeeded"
    assert "<request>\nhello\n</request>" in b.prompts[0].text


async def test_with_agent_memory_another_agent_is_refused(store: Store, tmp_path: Path) -> None:
    a, b = FakeAdapter("a"), FakeAdapter("b")
    registry = {"a": a, "b": b}
    harness = parse_settings('[harness]\nmemory = "agent"', "test").harness
    service = ExecService(
        registry,
        DiscoveryService(registry, store, DEFAULTS),
        store,
        tmp_path / "runs",
        harness=harness,
    )
    first = await service.execute(request(tmp_path, agent="a"))
    with pytest.raises(UserError, match="belongs to a"):
        await service.execute(
            request(tmp_path, agent="b", continue_session=SessionRef(first.run_id, "main"))
        )


async def test_agent_error_fails_the_run(store: Store, tmp_path: Path) -> None:
    def script(_text: str, _s: SessionHandle) -> Sequence[AgentEvent]:
        return [TextEvent("partial"), ErrorEvent("model overloaded")]

    result = await service_for(FakeAdapter("alpha", script=script), store, tmp_path).execute(
        request(tmp_path)
    )
    assert (result.status, result.error, result.output) == ("failed", "model overloaded", "partial")
    run = store.runs.get(result.run_id)
    assert run is not None
    assert run.status == "failed"


async def test_stop_event_cancels_cleanly(store: Store, tmp_path: Path) -> None:
    def script(_text: str, _s: SessionHandle) -> Sequence[AgentEvent]:
        return [TextEvent("working")] * 50 + [DoneEvent("end")]

    stop = asyncio.Event()
    service = service_for(FakeAdapter("alpha", script=script, delay=0.05), store, tmp_path)
    task = asyncio.create_task(service.execute(request(tmp_path), stop=stop))
    await asyncio.sleep(0.2)
    stop.set()
    result = await task
    assert result.status == "cancelled"
    (node,) = store.node_runs.list_by_run(result.run_id)
    assert node.status == "cancelled"


async def test_timeout_fails_the_run(store: Store, tmp_path: Path) -> None:
    def script(_text: str, _s: SessionHandle) -> Sequence[AgentEvent]:
        return [TextEvent("slow")] * 100 + [DoneEvent("end")]

    service = service_for(FakeAdapter("alpha", script=script, delay=0.05), store, tmp_path)
    result = await service.execute(request(tmp_path, timeout=0.2))
    assert result.status == "failed"
    assert result.error is not None
    assert "timed out" in result.error


async def test_crash_mid_stream_never_leaves_a_running_run(store: Store, tmp_path: Path) -> None:
    def script(_text: str, _s: SessionHandle) -> Sequence[AgentEvent]:
        raise RuntimeError("adapter bug")

    service = service_for(FakeAdapter("alpha", script=script), store, tmp_path)
    with pytest.raises(RuntimeError, match="adapter bug"):
        await service.execute(request(tmp_path))
    (run_dir,) = (tmp_path / "runs").iterdir()
    run = store.runs.get(run_dir.name)
    assert run is not None
    assert run.status == "failed"


def test_session_ref_parsing() -> None:
    assert SessionRef.parse("r1", "main") == SessionRef("r1", "main")
    assert SessionRef.parse("r1:planner", "main") == SessionRef("r1", "planner")
    with pytest.raises(UserError):
        SessionRef.parse(":x", "main")
    with pytest.raises(UserError):
        SessionRef.parse("r1:bad name", "main")
