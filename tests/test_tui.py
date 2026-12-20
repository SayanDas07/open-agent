"""The interactive chat: modes, commands, jobs, the session and the screen."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest
from textual.widgets import Input, RichLog

from src.adapters.base import (
    AgentCommandsEvent,
    AgentEvent,
    ContextEvent,
    DoneEvent,
    ModelInfo,
    PermissionLevel,
    SessionHandle,
    TextEvent,
)
from src.cli.context import AppContext, build_context
from src.tui.app import ChatApp
from src.tui.chat import ChatSession
from src.tui.commands import parse_command, split_pairs
from src.tui.jobs import Job, Jobs
from src.tui.modes import Mode
from src.utils.errors import UserError
from tests.fakes import FakeAdapter

# --- modes and commands ----------------------------------------------------------


def test_modes_map_to_permission_levels_and_cycle() -> None:
    assert [m.level for m in Mode] == [
        PermissionLevel.READ,
        PermissionLevel.EDIT,
        PermissionLevel.FULL,
    ]
    assert Mode.PLAN.next() is Mode.MANUAL
    assert Mode.AUTO.next() is Mode.PLAN


def test_parse_commands() -> None:
    command = parse_command('/run fix-tests "the parser" agent=alpha')
    assert command is not None
    assert (command.name, command.args) == ("run", ("fix-tests", "the parser", "agent=alpha"))
    assert parse_command("hello /there") is None
    assert parse_command("//not a command") is None
    assert split_pairs(("a", "b", "k=v", "x=1=2")) == (["a", "b"], {"k": "v", "x": "1=2"})
    with pytest.raises(ValueError, match="quotation"):
        parse_command('/run "unbalanced')


# --- jobs --------------------------------------------------------------------------


async def test_shell_job_output_and_stop(tmp_path: Path) -> None:
    seen: list[tuple[int, str]] = []
    jobs = Jobs(100, 1.0, lambda job, line: seen.append((job.id, line)))
    job = jobs.start_shell(
        ("/bin/sh", "-c"),
        "echo one; echo two",
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin"},
        background=False,
    )
    assert job.task is not None
    await job.task
    assert job.state == "done" and job.exit_code == 0
    assert list(job.tail) == ["one", "two"]
    assert (job.id, "") in seen  # the ending is reported

    slow = jobs.start_shell(
        ("/bin/sh", "-c"), "sleep 30", cwd=tmp_path, env={"PATH": "/usr/bin:/bin"}, background=True
    )
    assert jobs.foreground() is None
    assert jobs.stop(slow.id)
    assert slow.task is not None
    await asyncio.wait_for(slow.task, 10)
    assert slow.state == "stopped"
    assert not jobs.stop(slow.id)


async def test_workflow_job_reports_its_status(tmp_path: Path) -> None:
    jobs = Jobs(100, 1.0, lambda _job, _line: None)

    async def work(job: Job) -> str:
        jobs.emit(job, "working")
        return "succeeded"

    job = jobs.start_workflow("wf", work)
    assert job.task is not None
    await job.task
    assert job.state == "done" and list(job.tail) == ["working"]


# --- the chat session ----------------------------------------------------------------


@pytest.fixture
def context(tmp_path: Path) -> Iterator[AppContext]:
    def script(text: str, _session: SessionHandle) -> list[AgentEvent]:
        return [
            AgentCommandsEvent(("compact", "review")),
            ContextEvent(500, 1000),
            TextEvent(f"echo: {text}"),
            DoneEvent("end_turn", f"echo: {text}"),
        ]

    env = {
        "OPENAGENT_CONFIG_DIR": str(tmp_path / "cfg"),
        "OPENAGENT_DATA_DIR": str(tmp_path / "data"),
    }
    registry = {
        "alpha": FakeAdapter("alpha", script=script),
        "beta": FakeAdapter("beta", delay=0.5),
    }
    ctx = build_context(env, registry=registry)
    yield ctx
    ctx.close()


async def test_session_records_one_run_and_tracks_the_agent(
    context: AppContext, tmp_path: Path
) -> None:
    chat = ChatSession(context, tmp_path, Mode.MANUAL)
    status = await chat.open(None)
    assert status.id == "alpha"  # the first agent added
    first = await chat.send("hi")
    await chat.send("again")
    assert first.output == "echo: hi"
    assert chat.totals.prompts == 2
    assert (chat.totals.context_used, chat.totals.context_size) == (500, 1000)
    assert chat.agent_commands == ("compact", "review")
    runs = context.store.runs.list(5)
    assert len(runs) == 1 and runs[0].input == {"kind": "chat", "agent": "alpha"}
    adapter = context.registry["alpha"]
    assert isinstance(adapter, FakeAdapter)
    options = adapter.prompts[-1].session.options
    assert options.permissions is PermissionLevel.EDIT
    assert options.confirm_kinds == ("delete", "move", "execute")
    assert adapter.prompts[1].session is adapter.prompts[0].session  # one conversation


async def test_mode_controls_what_the_agent_may_do(context: AppContext, tmp_path: Path) -> None:
    chat = ChatSession(context, tmp_path, Mode.AUTO)
    await chat.open("alpha")
    await chat.send("x")
    adapter = context.registry["alpha"]
    assert isinstance(adapter, FakeAdapter)
    assert adapter.prompts[-1].session.options.permissions is PermissionLevel.FULL
    assert adapter.prompts[-1].session.options.confirm_kinds == ()


async def test_compact_uses_the_agents_command_or_rolls_over(
    context: AppContext, tmp_path: Path
) -> None:
    chat = ChatSession(context, tmp_path, Mode.PLAN, memory="agent")
    await chat.open("alpha")

    def pending() -> bool:
        return chat.pending_compact

    assert chat.compact() == "rollover"
    assert pending()
    await chat.send("learn the commands")
    assert not pending()  # the rollover happened with that prompt
    assert chat.compact() == "agent"


async def test_model_is_checked(context: AppContext, tmp_path: Path) -> None:
    chat = ChatSession(context, tmp_path, Mode.PLAN)
    await chat.open("alpha")
    chat.set_model("fake-small")
    with pytest.raises(UserError, match="no model"):
        chat.set_model("nope")
    with pytest.raises(UserError, match="unknown agent"):
        await chat.open("ghost")


# --- the screen ----------------------------------------------------------------------


def transcript(app: ChatApp) -> str:
    return "\n".join(line.text for line in app.query_one(RichLog).lines)


async def type_line(pilot: object, app: ChatApp, text: str) -> None:
    app.query_one("#prompt", Input).value = text
    await pilot.press("enter")  # type: ignore[attr-defined]


async def settle(pilot: object, app: ChatApp, needle: str, tries: int = 100) -> None:
    for _ in range(tries):
        await pilot.pause(0.02)  # type: ignore[attr-defined]
        if needle in transcript(app):
            return
    raise AssertionError(f"{needle!r} never appeared:\n{transcript(app)}")


async def test_prompt_commands_and_mode_keys(context: AppContext, tmp_path: Path) -> None:
    app = ChatApp(context, tmp_path, None)
    async with app.run_test() as pilot:
        await settle(pilot, app, "agent alpha")
        assert app.query_one("#prompt", Input).has_focus
        await type_line(pilot, app, "hello there")
        await settle(pilot, app, "echo: hello there")
        await settle(pilot, app, "done")
        await type_line(pilot, app, "/help")
        await settle(pilot, app, "/autocompact")
        await settle(pilot, app, "agent's own: /compact, /review")
        await pilot.press("shift+tab")
        await settle(pilot, app, "mode: AUTO")
        await type_line(pilot, app, "/mode plan")
        await settle(pilot, app, "mode: PLAN")
        await type_line(pilot, app, "/usage")
        await settle(pilot, app, "context: 500 of 1000 tokens (50%)")
        await type_line(pilot, app, "/nope")
        await settle(pilot, app, "unknown command /nope")
        await type_line(pilot, app, "/agents")
        await settle(pilot, app, "beta")


async def test_model_lists_every_agent_and_can_switch(tmp_path: Path) -> None:
    other = (ModelInfo("other-big"),)
    env = {
        "OPENAGENT_CONFIG_DIR": str(tmp_path / "cfg"),
        "OPENAGENT_DATA_DIR": str(tmp_path / "data"),
    }
    registry = {
        "alpha": FakeAdapter("alpha"),
        "beta": FakeAdapter("beta", info_overrides={"models": other}),
    }
    context = build_context(env, registry=registry)
    app = ChatApp(context, tmp_path, "alpha")
    async with app.run_test() as pilot:
        await settle(pilot, app, "agent alpha")
        await type_line(pilot, app, "/model fake-small")
        await settle(pilot, app, "model: fake-small")
        await type_line(pilot, app, "/model")
        await settle(pilot, app, "choose one")
        listed = transcript(app)
        assert "* fake-small" in listed and "other-big" in listed
        assert listed.index("* fake-small") < listed.index("beta") < listed.index("other-big")

        await type_line(pilot, app, "/model other-big")
        await settle(pilot, app, "use /model beta other-big")
        await type_line(pilot, app, "/model beta nope")
        await settle(pilot, app, "no model")
        assert app.chat.agent is not None
        assert (app.chat.agent.id, app.chat.model) == ("alpha", "fake-small")

        await type_line(pilot, app, "/model beta other-big")
        await settle(pilot, app, "agent: beta (new conversation)")
        assert (app.chat.agent.id, app.chat.model) == ("beta", "other-big")
    context.close()


async def test_escape_stops_a_working_agent(context: AppContext, tmp_path: Path) -> None:
    app = ChatApp(context, tmp_path, "beta")
    async with app.run_test() as pilot:
        await settle(pilot, app, "agent beta")
        await type_line(pilot, app, "take your time")
        await pilot.pause(0.1)
        await pilot.press("escape")
        await settle(pilot, app, "stopped")


async def test_shell_commands_and_background(context: AppContext, tmp_path: Path) -> None:
    app = ChatApp(context, tmp_path, None)
    async with app.run_test() as pilot:
        await settle(pilot, app, "agent alpha")
        await type_line(pilot, app, "!echo from-shell")
        await settle(pilot, app, "from-shell")
        await settle(pilot, app, "job 1 done")
        app.query_one("#prompt", Input).value = "!sleep 30"
        await pilot.press("ctrl+b")
        await settle(pilot, app, "job 2 in the background")
        await type_line(pilot, app, "/jobs")
        await settle(pilot, app, "sleep 30")
        await type_line(pilot, app, "/kill 2")
        await settle(pilot, app, "job 2 stopped")


async def test_permission_question_remembers_allow_always(
    context: AppContext, tmp_path: Path
) -> None:
    app = ChatApp(context, tmp_path, None)
    async with app.run_test() as pilot:
        await settle(pilot, app, "agent alpha")
        # Agents ask from inside the app's worker; do the same here.
        first = app.run_worker(app._confirm('Allow execute in /tmp? "ls" null'))
        await pilot.pause(0.2)
        await pilot.press("a")
        await first.wait()
        assert first.result is True
        again = app.run_worker(app._confirm('Allow execute in /tmp? "pwd" null'))
        await again.wait()
        assert again.result is True  # allowed for this chat, not asked again
        refused = app.run_worker(app._confirm('Allow delete in /tmp? "x" null'))
        await pilot.pause(0.2)
        await pilot.press("escape")
        await refused.wait()
        assert refused.result is False


async def test_no_agents_explains_how_to_add_one(tmp_path: Path) -> None:
    env = {"OPENAGENT_CONFIG_DIR": str(tmp_path / "c"), "OPENAGENT_DATA_DIR": str(tmp_path / "d")}
    ctx = build_context(env)
    try:
        app = ChatApp(ctx, tmp_path, None)
        async with app.run_test() as pilot:
            await settle(pilot, app, "openagent agents add")
    finally:
        ctx.close()
