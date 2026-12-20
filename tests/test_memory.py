"""openagent as the source of truth: its history, window and compaction."""

from __future__ import annotations

from pathlib import Path

from src.adapters.base import (
    AgentEvent,
    ContextEvent,
    DoneEvent,
    ErrorEvent,
    PermissionLevel,
    SessionHandle,
    TextEvent,
    ToolCallEvent,
)
from src.config.settings import parse_settings
from src.harness.exec_service import ExecResult, ExecService, SessionRef
from src.harness.memory import Memory, tool_list
from src.store.store import Store
from tests.fakes import FakeAdapter, request_of
from tests.test_exec_service import request
from tests.test_harness import service

SUMMARY = "Summary: the parser was fixed."


def agent(*, window: int = 1_000_000, summary_fails: bool = False) -> FakeAdapter:
    """An agent that answers each request, reports a window and can summarise."""

    def script(text: str, session: SessionHandle) -> list[AgentEvent]:
        if text.startswith("Summarise the conversation"):
            if summary_fails:
                return [ErrorEvent("no")]
            assert session.options.permissions is PermissionLevel.READ
            return [DoneEvent("end_turn", SUMMARY)]
        ask = request_of(text)
        return [
            ToolCallEvent(f"Read {ask}.py"),
            ContextEvent(100, window),
            DoneEvent("end_turn", f"did {ask} " + "x" * 1500),
        ]

    return FakeAdapter("alpha", script=script)


async def chain(runner: ExecService, tmp_path: Path, prompts: list[str]) -> list[ExecResult]:
    results: list[ExecResult] = []
    for prompt in prompts:
        ref = SessionRef(results[-1].run_id, "main") if results else None
        results.append(await runner.execute(request(tmp_path, prompt=prompt, continue_session=ref)))
    return results


def history(store: Store, result: ExecResult, config: str = "") -> Memory:
    session = store.sessions.find(result.run_id, "main")
    assert session is not None
    return Memory(store, session.id, parse_settings("[harness]\n" + config, "t").harness)


async def test_each_prompt_is_a_fresh_session_carrying_the_history(
    store: Store, tmp_path: Path
) -> None:
    adapter = agent()
    results = await chain(service(adapter, store, tmp_path, ""), tmp_path, ["one", "two", "three"])
    ids = {r.agent_session_id for r in results}
    assert len(ids) == 3  # the agent's own sessions are never reused
    last = adapter.prompts[-1].text
    assert request_of(last) == "three"
    assert last.index("<request>\none") < last.index("<request>\ntwo")
    assert "<tools_used>\nRead one.py" in last
    memory = history(store, results[-1])
    assert [t.request for t in memory.turns()] == ["one", "two", "three"]
    assert memory.window() == 1_000_000  # as the agent reported it


async def test_history_is_summarised_when_it_outgrows_its_share(
    store: Store, tmp_path: Path
) -> None:
    adapter = agent(window=2048)  # history may use 0.3 * 2048 = 614 tokens
    runner = service(adapter, store, tmp_path, "")
    results = await chain(runner, tmp_path, ["one", "two", "three", "four"])
    summaries = [p for p in adapter.prompts if p.text.startswith("Summarise")]
    assert summaries, "the history never compacted"
    last = adapter.prompts[-1].text
    assert f"<summary>\n{SUMMARY}\n</summary>" in last
    assert request_of(last) == "four"
    memory = history(store, results[-1])
    assert memory.summary() == SUMMARY
    assert len(memory.turns()) < 4  # older turns folded, still recorded
    # A continued run copies the summary and the turns still kept in full.
    assert store.turns.count(memory.session_id) == len(memory.turns())
    events = "".join((r.run_dir / "events.jsonl").read_text() for r in results)
    assert '"type": "context_compacted"' in events and '"by": "agent"' in events


async def test_summary_falls_back_to_excerpts(store: Store, tmp_path: Path) -> None:
    adapter = agent(window=2048, summary_fails=True)
    results = await chain(service(adapter, store, tmp_path, ""), tmp_path, ["a", "b", "c", "d"])
    memory = history(store, results[-1])
    assert "- asked: a / got: did a" in memory.summary()
    assert all(r.status == "succeeded" for r in results)


async def test_unfinished_turns_are_remembered(store: Store, tmp_path: Path) -> None:
    def script(_text: str, _s: SessionHandle) -> list[AgentEvent]:
        return [TextEvent("half done"), ErrorEvent("network down")]

    runner = service(FakeAdapter("alpha", script=script), store, tmp_path, "")
    result = await runner.execute(request(tmp_path, prompt="fix it"))
    [turn] = history(store, result).turns()
    assert turn.answer == "half done\n[did not finish: network down]"


def test_recent_turns_stay_in_full_and_tools_are_bounded(store: Store, tmp_path: Path) -> None:
    now = "2026-01-01T00:00:00Z"
    store.runs.create("r1", {}, str(tmp_path), now)
    store.sessions.create("s1", "r1", "main", "alpha", None, now)
    memory = Memory(store, "s1", parse_settings("", "t").harness)
    for word in ("old", "mid", "new"):
        memory.record(word, word * 200, ["Read a", "Read a", "Edit b"])
    fold, keep = memory.split()
    assert [t.request for t in fold + keep] == ["old", "mid", "new"]
    assert keep and keep[-1].request == "new"
    assert memory.split(force=True) == (memory.turns(), [])
    assert memory.turns()[0].tools == ("Read a", "Edit b")
    assert len(tool_list([f"t{i}" for i in range(50)])) == 21
    assert memory.compose("next").endswith("Current request:\nnext")


async def test_chat_keeps_every_turn_and_compact_folds_them(tmp_path: Path) -> None:
    from src.cli.context import build_context
    from src.tui.chat import ChatSession
    from src.tui.modes import Mode

    adapter = agent()
    env = {"OPENAGENT_CONFIG_DIR": str(tmp_path / "c"), "OPENAGENT_DATA_DIR": str(tmp_path / "d")}
    ctx = build_context(env, registry={"alpha": adapter})
    try:
        chat = ChatSession(ctx, tmp_path, Mode.PLAN)
        assert chat.memory == "openagent"  # the default
        await chat.open("alpha")
        for word in ("one", "two", "three"):
            await chat.send(word)
        assert chat.history()[0] == 3
        assert chat.compact() == "openagent"
        outcome = await chat.send("four")
        assert outcome.compacted == 3
        assert f"<summary>\n{SUMMARY}" in adapter.prompts[-1].text
        assert chat.history()[0] == 1  # only "four" is kept in full
        assert chat.run_id is not None
        session = ctx.store.sessions.find(chat.run_id, "main")
        assert session is not None and ctx.store.turns.count(session.id) == 4
    finally:
        ctx.close()
