"""Cross-layer harness behavior with real SQLite and scripted agents."""

from pathlib import Path
from typing import Any

import pytest

from src.adapters.base import (
    AgentEvent,
    ContextEvent,
    DoneEvent,
    ErrorEvent,
    PermissionLevel,
    TextEvent,
    ToolCallEvent,
    Usage,
)
from src.adapters.file_tools import reply
from src.config.settings import parse_settings
from src.discovery.service import DiscoveryService
from src.harness.exec_service import ExecService, SessionRef
from src.store.store import Store
from tests.fakes import FakeAdapter
from tests.test_exec_service import request


def service(adapter: FakeAdapter, store: Store, root: Path, config: str) -> ExecService:
    settings = parse_settings("[harness]\n" + config, "test")
    registry = {"alpha": adapter}
    return ExecService(
        registry,
        DiscoveryService(registry, store, settings),
        store,
        root / "runs",
        harness=settings.harness,
    )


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


async def test_autocompact_rolls_over_when_the_agent_reports_a_full_context(
    store: Store, tmp_path: Path
) -> None:
    events: list[AgentEvent] = [ContextEvent(900, 1024), DoneEvent("end_turn", "use the parser")]
    adapter = FakeAdapter("alpha", script=lambda *_: events)
    runner = service(adapter, store, tmp_path, 'memory = "agent"\nautocompact = true')
    first = await runner.execute(request(tmp_path))
    second = await runner.execute(
        request(tmp_path, continue_session=SessionRef(first.run_id, "main"), prompt="fix it")
    )
    assert first.agent_session_id != second.agent_session_id
    assert "use the parser" in adapter.prompts[-1].text
    assert adapter.prompts[-1].text.endswith("fix it")
    assert "context_compacted" in (second.run_dir / "events.jsonl").read_text()


async def test_with_agent_memory_the_agent_compacts_its_own_context(
    store: Store, tmp_path: Path
) -> None:
    events: list[AgentEvent] = [ContextEvent(1000, 1024), DoneEvent("end_turn", "ok")]
    adapter = FakeAdapter("alpha", script=lambda *_: events)
    runner = service(adapter, store, tmp_path, 'memory = "agent"')
    first = await runner.execute(request(tmp_path))
    second = await runner.execute(
        request(tmp_path, continue_session=SessionRef(first.run_id, "main"), prompt="next")
    )
    assert first.agent_session_id == second.agent_session_id
    assert adapter.prompts[-1].text == "next"


async def test_reported_input_tokens_alone_do_not_trigger_compaction(
    store: Store, tmp_path: Path
) -> None:
    # Input tokens count every internal turn of the agent, not what stays in context.
    event = DoneEvent("end_turn", "ok", Usage(input_tokens=10_000_000))
    adapter = FakeAdapter("alpha", script=lambda *_: [event])
    runner = service(adapter, store, tmp_path, 'memory = "agent"\nautocompact = true')
    first = await runner.execute(request(tmp_path))
    second = await runner.execute(
        request(tmp_path, continue_session=SessionRef(first.run_id, "main"), prompt="next")
    )
    assert first.agent_session_id == second.agent_session_id


async def test_zero_budgets_mean_no_limit(store: Store, tmp_path: Path) -> None:
    event = DoneEvent("end_turn", "ok", Usage(input_tokens=10_000_000, cost_usd=999.0))
    adapter = FakeAdapter("alpha", script=lambda *_: [event])
    result = await service(adapter, store, tmp_path, "").execute(request(tmp_path))
    assert result.status == "succeeded"


def test_file_tools_are_scoped_strict_and_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "test.txt"
    path.write_bytes(b"one\r\ntwo\r\n")
    enabled = ["search_lines"]
    listing = reply({"method": "tools/list"}, tmp_path, enabled, 1024)
    assert [t["name"] for t in listing["tools"]] == enabled

    def invoke(name: str, **args: Any) -> dict[str, Any]:
        params = {"name": name, "arguments": {"path": "test.txt", **args}}
        return reply({"method": "tools/call", "params": params}, tmp_path, enabled, 1024)

    assert "2: two" in str(invoke("search_lines", query="two"))
    edit = {"expected": "two", "replacement": "three"}
    assert invoke("replace_line", line=2, **edit)["isError"]
    enabled.append("replace_line")
    assert invoke("replace_line", line="2", **edit)["isError"]
    assert invoke("replace_line", line=2, extra=True, **edit)["isError"]
    assert invoke("replace_line", line=1, **edit)["isError"]
    assert not invoke("replace_line", line=2, **edit)["isError"]
    inode = path.stat().st_ino
    assert "Already applied" in str(invoke("replace_line", line=2, **edit))
    assert path.stat().st_ino == inode
    assert path.read_bytes() == b"one\r\nthree\r\n"
    (tmp_path / "link").symlink_to(path)
    for name in ("link", "../test.txt", str(path), ".git/config"):
        assert invoke("search_lines", query="three", path=name)["isError"]
