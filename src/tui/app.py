"""The interactive chat screen (textual).

Type a prompt to talk to the current agent, ``/command`` for openagent's commands,
``!command`` to run a shell command. Esc stops the agent, Shift+Tab cycles the
mode, Ctrl+B sends a shell command to the background.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from rich.markdown import Markdown
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, RichLog, Static

from src.adapters.base import (
    AgentEvent,
    DoneEvent,
    ErrorEvent,
    PermissionDeniedEvent,
    SessionEvent,
    TextEvent,
    ToolCallEvent,
)
from src.config.paths import SHIPPED_WORKFLOWS_DIR
from src.engine.runner import HumanAnswer
from src.engine.spec import find_workflow, list_workflows, load_workflow
from src.tui.chat import ChatSession
from src.tui.commands import COMMANDS, KEYS, Command, parse_command, split_pairs
from src.tui.jobs import Job, Jobs
from src.tui.modes import Mode
from src.ui.render import format_usage, status_label
from src.ui.runs import describe_record, event_record
from src.utils.errors import UserError

if TYPE_CHECKING:
    from src.cli.context import AppContext

_QUIT_WINDOW = 2.0
"""Seconds within which a second Ctrl+C on an empty input quits."""


class Question(ModalScreen[str]):
    """A question with single-key answers, e.g. allow once / always / no."""

    CSS = """
    Question { align: center middle; }
    #box { width: 80%; height: auto; border: round $warning; padding: 1 2; background: $panel; }
    """

    def __init__(self, text: str, answers: dict[str, str]) -> None:
        super().__init__()
        self._text = text
        self._answers = answers

    def compose(self) -> ComposeResult:
        """Show the question and the keys that answer it."""
        keys = "   ".join(f"[{k}] {label}" for k, label in self._answers.items())
        with Vertical(id="box"):
            yield Static(Text(self._text))
            yield Static(Text(keys, style="bold"))

    def on_key(self, event: Any) -> None:
        """Answer with a listed key."""
        key = str(event.key)
        if key in self._answers:
            event.stop()
            self.dismiss(key)

    def refuse(self) -> None:
        """Answer with the last listed key (the refusal); Esc does this."""
        self.dismiss(list(self._answers)[-1])


class Comment(ModalScreen[str]):
    """Ask for a line of free text (a comment on an approval)."""

    CSS = """
    Comment { align: center middle; }
    #box { width: 80%; height: auto; border: round $accent; padding: 1 2; background: $panel; }
    """

    def __init__(self, text: str) -> None:
        super().__init__()
        self._text = text

    def compose(self) -> ComposeResult:
        """Show the question and an input."""
        with Vertical(id="box"):
            yield Static(Text(self._text))
            yield Input(id="comment", placeholder="optional; Enter to send")

    def on_mount(self) -> None:
        """Focus the input."""
        self.query_one(Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Return the text."""
        event.stop()
        self.dismiss(event.value)

    def refuse(self) -> None:
        """Return no comment; Esc does this."""
        self.dismiss("")


class ChatApp(App[None]):
    """Chat with one agent at a time, with slash commands, modes and background jobs."""

    TITLE = "openagent"
    CSS = """
    #log { height: 1fr; border: none; padding: 0 1; }
    #status { height: 1; padding: 0 1; background: $boost; }
    #prompt { margin: 0 1; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "interrupt", "Stop", priority=True),
        Binding("shift+tab", "cycle_mode", "Mode", priority=True),
        Binding("ctrl+b", "background", "Background", priority=True),
        Binding("ctrl+c", "clear_or_quit", "Clear / quit", priority=True),
        Binding("ctrl+d", "quit", "Quit", priority=True),
    ]

    def __init__(
        self, context: AppContext, cwd: Path, agent: str | None, mode: Mode | None = None
    ) -> None:
        super().__init__()
        settings = context.settings
        self.ctx = context
        self.chat = ChatSession(
            context,
            cwd,
            mode or Mode(settings.chat.mode),
            memory=settings.harness.memory,
            autocompact=settings.harness.autocompact,
        )
        self._first_agent = agent
        self.jobs = Jobs(settings.chat.max_log_lines, settings.processes.kill_grace, self._job_line)
        self._stop: asyncio.Event | None = None
        self._busy = False
        self._always: set[str] = set()
        self._last_ctrl_c = 0.0

    # ------------------------------------------------------------------ layout

    def compose(self) -> ComposeResult:
        """Transcript, status line, prompt."""
        yield RichLog(
            id="log", wrap=True, markup=False, max_lines=self.ctx.settings.chat.max_log_lines
        )
        yield Static(id="status")
        yield Input(id="prompt", placeholder="Ask the agent, /help for commands, !cmd for shell")

    async def on_mount(self) -> None:
        """Focus the prompt and open the first agent."""
        self.query_one("#prompt", Input).focus()
        self.say(Text("openagent: /help for commands and keys", style="bold"))
        await self._open(self._first_agent)

    @property
    def log_view(self) -> RichLog:
        """The transcript widget."""
        return self.query_one("#log", RichLog)

    def say(self, content: Any) -> None:
        """Add something to the transcript."""
        self.log_view.write(content)

    def warn(self, message: str) -> None:
        """Add a warning line."""
        self.say(Text(message, style="yellow"))

    def error(self, message: str) -> None:
        """Add an error line."""
        self.say(Text(message, style="red"))

    def refresh_status(self) -> None:
        """Redraw the status line."""
        chat, totals = self.chat, self.chat.totals
        agent = chat.agent.id if chat.agent else "no agent"
        parts = [
            agent,
            chat.model or "default model",
            chat.mode.value.upper(),
            f"{totals.prompts} prompts",
            f"{totals.input}/{totals.output} tok",
        ]
        if totals.context_used is not None:
            size = f"/{totals.context_size}" if totals.context_size else ""
            parts.append(f"ctx {totals.context_used}{size}")
        if chat.memory == "openagent":
            _, used, budget = chat.history()
            parts.append(f"memory openagent {used}/{budget or '?'}")
        else:
            parts.append(f"memory agent · autocompact {'on' if chat.autocompact else 'off'}")
        running = len(self.jobs.running())
        if running:
            parts.append(f"{running} job{'s' if running != 1 else ''}")
        if self._busy:
            parts.append("working... (Esc to stop)")
        self.query_one("#status", Static).update(Text(" · ".join(parts)))

    # ------------------------------------------------------------------ input

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        """Handle a prompt, a /command or a !shell command."""
        if event.input.id != "prompt":
            return
        text = event.value
        event.input.value = ""
        await self.handle(text)

    async def handle(self, text: str) -> None:
        """Dispatch one line of input."""
        stripped = text.strip()
        if not stripped:
            return
        if stripped.startswith("!"):
            self._shell(stripped[1:].strip(), background=False)
            return
        try:
            command = parse_command(stripped)
        except ValueError as error:
            self.error(f"cannot parse: {error}")
            return
        if command is not None:
            if command.name in COMMANDS:
                await self._command(command)
                return
            if command.name in self.chat.agent_commands:
                self._prompt(stripped)
                return
            self.error(f"unknown command /{command.name}; /help lists them")
            return
        self._prompt(stripped)

    # ------------------------------------------------------------------ agent turns

    def _prompt(self, text: str) -> None:
        if self._busy:
            self.warn("the agent is still working; Esc stops it")
            return
        if self.chat.agent is None:
            self.error("no agent; add one with `openagent agents add`, then /agent NAME")
            return
        self.say(Text(f"> {text}", style="bold cyan"))
        self.run_worker(self._turn(text), group="agent", exclusive=True)

    async def _turn(self, text: str) -> None:
        self._stop = asyncio.Event()
        self._busy = True
        self.refresh_status()
        started = time.monotonic()
        try:
            outcome = await self.chat.send(
                text, on_event=self._show, confirm=self._confirm, stop=self._stop
            )
        except UserError as error:
            self.error(str(error))
            return
        finally:
            self._busy = False
            self._stop = None
            self.refresh_status()
        elapsed = f"{time.monotonic() - started:.1f}s"
        usage = format_usage(outcome.usage)
        detail = " · ".join(p for p in (elapsed, usage) if p)
        if outcome.compacted:
            self.say(
                Text(f"history compacted: {outcome.compacted} older turns summarised", style="dim")
            )
        if outcome.status == "succeeded":
            self.say(Text(f"done · {detail}", style="dim"))
        elif outcome.status == "cancelled":
            self.warn(f"stopped · {detail}")
        else:
            self.error(f"failed: {outcome.error}")

    def _show(self, event: AgentEvent) -> None:
        if isinstance(event, TextEvent):
            self.say(Markdown(event.chunk))
        elif isinstance(event, ToolCallEvent):
            self.say(Text(f"-> {event.title}", style="dim"))
        elif isinstance(event, PermissionDeniedEvent):
            self.warn(f"refused: {event.tool}")
        elif isinstance(event, ErrorEvent):
            self.error(event.message)
        elif isinstance(event, SessionEvent):
            self.say(Text(f"session {event.agent_session_id}", style="dim"))
        elif isinstance(event, DoneEvent):
            pass
        self.refresh_status()

    async def _ask(self, text: str, answers: dict[str, str]) -> str:
        future: asyncio.Future[str] = asyncio.get_running_loop().create_future()

        def done(answer: str | None) -> None:
            future.set_result(answer or list(answers)[-1])

        self.push_screen(Question(text, answers), callback=done)
        return await future

    async def _confirm(self, question: str) -> bool:
        """Answer an agent's permission request (MANUAL mode asks; see harness.confirm)."""
        kind = question.removeprefix("Allow ").split(" ", 1)[0]
        if kind in self._always:
            return True
        answer = await self._ask(
            question, {"y": "allow once", "a": f"allow {kind} for this chat", "n": "refuse"}
        )
        if answer == "a":
            self._always.add(kind)
        return answer in ("y", "a")

    # ------------------------------------------------------------------ keys

    def action_interrupt(self) -> None:
        """Esc: answer an open question with its refusal, else stop the agent or shell."""
        if isinstance(self.screen, Question | Comment):
            self.screen.refuse()
            return
        if self._busy and self._stop is not None:
            self._stop.set()
            self.warn("stopping...")
            return
        job = self.jobs.foreground()
        if job is not None:
            self.jobs.stop(job.id)
            self.warn(f"stopping job {job.id}...")

    def action_cycle_mode(self) -> None:
        """Shift+Tab: PLAN -> MANUAL -> AUTO."""
        self.chat.mode = self.chat.mode.next()
        self.say(Text(f"mode: {self.chat.mode.value.upper()}", style="magenta"))
        self.refresh_status()

    def action_background(self) -> None:
        """Ctrl+B: run the typed !command in the background, or background the running one."""
        prompt = self.query_one("#prompt", Input)
        if prompt.value.strip().startswith("!"):
            command = prompt.value.strip()[1:].strip()
            prompt.value = ""
            self._shell(command, background=True)
            return
        job = self.jobs.foreground()
        if job is None:
            self.warn("nothing to send to the background (type !command, then Ctrl+B)")
            return
        job.background = True
        self.say(Text(f"job {job.id} continues in the background (/jobs {job.id})", style="dim"))
        self.refresh_status()

    def action_clear_or_quit(self) -> None:
        """Ctrl+C: clear the input; twice on an empty input quits."""
        prompt = self.query_one("#prompt", Input)
        if prompt.value:
            prompt.value = ""
            return
        now = time.monotonic()
        if now - self._last_ctrl_c < _QUIT_WINDOW:
            self.exit()
            return
        self._last_ctrl_c = now
        self.warn("press Ctrl+C again to quit")

    async def action_quit(self) -> None:
        """Ctrl+D: quit."""
        self.exit()

    async def on_unmount(self) -> None:
        """Stop background work and close the conversation."""
        await self.jobs.close()
        self.chat.finish()

    # ------------------------------------------------------------------ jobs

    def _shell(self, command: str, *, background: bool) -> None:
        if not command:
            self.warn("nothing to run after !")
            return
        if not background and self.jobs.foreground() is not None:
            self.warn("a command is already running in the foreground; Ctrl+B to background it")
            return
        job = self.jobs.start_shell(
            self.ctx.settings.run.shell,
            command,
            cwd=self.chat.cwd,
            env=dict(os.environ),
            background=background,
        )
        where = "in the background" if background else "(Esc stops, Ctrl+B backgrounds)"
        self.say(Text(f"$ {command}  job {job.id} {where}", style="bold"))
        self.refresh_status()

    def _job_line(self, job: Job, line: str) -> None:
        if line == "" and job.state != "running":
            code = f" (exit {job.exit_code})" if job.exit_code is not None else ""
            style = "green" if job.state == "done" else "yellow"
            self.say(Text(f"job {job.id} {job.state}{code}: {job.title}", style=style))
            self.refresh_status()
            return
        if job.kind == "workflow":
            self.say(Text(f"[run {job.id}] {line}", style="dim"))
        elif not job.background:
            self.say(Text(line))

    # ------------------------------------------------------------------ commands

    async def _open(self, agent: str | None) -> None:
        try:
            status = await self.chat.open(agent, self.warn)
        except UserError as error:
            self.error(str(error))
            self.refresh_status()
            return
        self._always.clear()
        self.say(
            Text.assemble(
                ("agent ", "dim"),
                (status.id, "bold"),
                (f" {status.display_name} {status.version or ''} ", "dim"),
                status_label(status),
            )
        )
        self.refresh_status()

    async def _command(self, command: Command) -> None:
        handler = getattr(self, f"_cmd_{command.name}")
        try:
            await handler(command.args)
        except UserError as error:
            self.error(str(error))
        self.refresh_status()

    async def _cmd_help(self, _args: tuple[str, ...]) -> None:
        self.say(Text("commands", style="bold"))
        for name, text in COMMANDS.items():
            self.say(Text.assemble((f"  /{name:<12}", "cyan"), text))
        if self.chat.agent_commands:
            names = ", ".join(f"/{n}" for n in self.chat.agent_commands)
            self.say(Text.assemble(("  agent's own: ", "cyan"), names))
        self.say(Text("keys", style="bold"))
        for key, text in KEYS.items():
            self.say(Text.assemble((f"  {key:<12}", "cyan"), text))
        self.say(Text("modes: PLAN looks only · MANUAL asks before commands · AUTO never asks"))

    async def _cmd_agents(self, _args: tuple[str, ...]) -> None:
        statuses = await self.ctx.discovery.list()
        if not statuses:
            self.warn("no agents yet; add one with `openagent agents add NAME -- COMMAND`")
        for status in statuses:
            current = " (current)" if self.chat.agent and self.chat.agent.id == status.id else ""
            self.say(
                Text.assemble(
                    (f"  {status.id:<12}", "bold"),
                    status_label(status),
                    (f"  {status.version or '-'}  {len(status.models)} models{current}", "dim"),
                )
            )

    async def _cmd_agent(self, args: tuple[str, ...]) -> None:
        if not args:
            raise UserError("usage: /agent NAME (see /agents)")
        if self._busy:
            raise UserError("the agent is still working; Esc stops it first")
        await self._open(args[0])

    async def _cmd_model(self, args: tuple[str, ...]) -> None:
        if not args:
            await self._list_models()
            return
        if len(args) > 2:
            raise UserError("usage: /model [AGENT] ID")
        current = self.chat.agent.id if self.chat.agent else None
        if len(args) == 2:
            agent_id, model = args
        else:
            model = args[0]
            owners = [
                s.id
                for s in await self.ctx.discovery.list()
                if any(m.id == model for m in s.models)
            ]
            if owners and current not in owners:
                choices = " or ".join(f"/model {owner} {model}" for owner in owners)
                raise UserError(f"{model} belongs to another agent; use {choices}")
            if current is None:
                raise UserError("no agent")
            agent_id = current
        if agent_id != current:
            if self._busy:
                raise UserError("the agent is still working; Esc stops it first")
            await self.chat.use_model(agent_id, model, self.warn)
            self._always.clear()
            self.say(Text(f"agent: {agent_id} (new conversation)", style="magenta"))
        else:
            self.chat.set_model(model)
        self.say(Text(f"model: {model}", style="magenta"))

    async def _list_models(self) -> None:
        """List the models of every agent, marking the one in use."""
        statuses = await self.ctx.discovery.list()
        if not statuses:
            self.warn("no agents yet; add one with `openagent agents add NAME -- COMMAND`")
            return
        for status in statuses:
            current = self.chat.agent is not None and self.chat.agent.id == status.id
            self.say(
                Text.assemble(
                    (status.id, "bold"),
                    (f"  {status.display_name}  ", "dim"),
                    status_label(status),
                    ("  (current)" if current else "", "dim"),
                )
            )
            if not status.models:
                self.say(Text("    reports no models; any name is passed through", style="dim"))
            for model in status.models:
                mark = "*" if current and model.id == self.chat.model else " "
                self.say(Text(f"  {mark} {model.id}  {model.description or ''}".rstrip()))
        self.say(Text("choose one: /model ID, or /model AGENT ID for another agent", style="dim"))

    async def _cmd_mode(self, args: tuple[str, ...]) -> None:
        if args:
            try:
                self.chat.mode = Mode(args[0].lower())
            except ValueError as error:
                raise UserError("usage: /mode plan|manual|auto") from error
        self.say(Text(f"mode: {self.chat.mode.value.upper()}", style="magenta"))

    async def _cmd_new(self, _args: tuple[str, ...]) -> None:
        if self._busy:
            raise UserError("the agent is still working; Esc stops it first")
        self.chat.finish()
        self._always.clear()
        self.say(Text("new conversation", style="magenta"))

    async def _cmd_clear(self, _args: tuple[str, ...]) -> None:
        self.log_view.clear()

    async def _cmd_usage(self, _args: tuple[str, ...]) -> None:
        totals = self.chat.totals
        self.say(Text("this conversation", style="bold"))
        self.say(
            f"  {totals.prompts} prompts · {totals.input} in · {totals.output} out"
            f" · {totals.cached} cached · ${totals.cost:.4f}"
        )
        if totals.context_used is not None:
            size = totals.context_size
            share = f" ({100 * totals.context_used / size:.0f}%)" if size else ""
            self.say(f"  context: {totals.context_used} of {size or '?'} tokens{share}")
        turns, used, budget = self.chat.history()
        self.say(
            f"  memory: {self.chat.memory}"
            + (
                f" · history {used} of {budget} tokens · {turns} turns in full"
                if self.chat.memory == "openagent"
                else ""
            )
        )
        self.say(Text("all runs, per agent (as each agent reported it)", style="bold"))
        usage = self.ctx.store.node_runs.usage_by_agent()
        if not usage:
            self.say("  nothing recorded yet")
        for agent, entry in sorted(usage.items()):
            self.say(
                f"  {agent:<12} {int(entry['prompts'])} prompts · {int(entry['input'])} in"
                f" · {int(entry['output'])} out · {int(entry['cached'])} cached"
                f" · ${entry['cost']:.4f}"
            )
        self.say(Text("plan quotas are not available over ACP; check each provider", style="dim"))

    async def _cmd_compact(self, _args: tuple[str, ...]) -> None:
        how = self.chat.compact()
        if how == "openagent":
            self.say(
                Text(
                    "the next prompt first summarises the history openagent keeps", style="magenta"
                )
            )
        elif how == "agent":
            self._prompt("/compact")
        else:
            self.say(
                Text("the next prompt starts a fresh session carrying excerpts", style="magenta")
            )

    async def _cmd_memory(self, args: tuple[str, ...]) -> None:
        if args:
            choice = args[0].lower()
            if choice not in ("openagent", "agent"):
                raise UserError("usage: /memory openagent|agent")
            self.chat.memory = "openagent" if choice == "openagent" else "agent"
        if self.chat.memory == "openagent":
            state = "openagent (each prompt starts fresh and carries openagent's history)"
        else:
            state = "agent (the agent keeps its own session; openagent still records it)"
        self.say(Text(f"memory: {state}", style="magenta"))
        self.refresh_status()

    async def _cmd_autocompact(self, args: tuple[str, ...]) -> None:
        if args:
            if args[0].lower() not in ("on", "off"):
                raise UserError("usage: /autocompact on|off")
            self.chat.autocompact = args[0].lower() == "on"
        state = "on" if self.chat.autocompact else "off (the agent compacts its own context)"
        self.say(Text(f"autocompact: {state}", style="magenta"))

    async def _cmd_workflows(self, _args: tuple[str, ...]) -> None:
        for name, path in list_workflows(self.ctx.paths.workflows_dir, SHIPPED_WORKFLOWS_DIR):
            try:
                workflow = load_workflow(path).workflow
            except UserError:
                self.say(f"  {name:<18} (invalid)")
                continue
            needs = ", ".join(
                n for n, s in workflow.inputs.items() if s.required and s.default is None
            )
            self.say(f"  {name:<18} {workflow.description or ''}  inputs: {needs or 'none'}")

    async def _workflow_job(self, title: str, start: Any) -> None:
        human = _ScreenHuman(self)

        async def work(job: Job) -> str:
            def emit(node: str | None, event: AgentEvent | dict[str, Any]) -> None:
                line = describe_record(event_record(event))
                if line is not None:
                    self.jobs.emit(job, f"[{node}] {line.plain}" if node else line.plain)

            outcome = await start(human, emit, job.stop)
            self.jobs.emit(job, f"{outcome.status}: branch {outcome.branch}")
            if outcome.status == "succeeded":
                self.jobs.emit(job, f"next: openagent merge {outcome.run_id}")
            elif outcome.error:
                self.jobs.emit(job, f"{outcome.error} (/resume {outcome.run_id})")
            return str(outcome.status)

        job = self.jobs.start_workflow(title, work)
        self.say(Text(f"workflow job {job.id} started: {title} (/kill {job.id} stops it)"))

    async def _cmd_run(self, args: tuple[str, ...]) -> None:
        if not args:
            raise UserError("usage: /run WORKFLOW [task] [key=value ...]")
        words, given = split_pairs(args[1:])
        path = find_workflow(args[0], self.ctx.paths.workflows_dir, SHIPPED_WORKFLOWS_DIR)
        if words:
            spec = load_workflow(path).workflow
            target = "task" if "task" in spec.inputs else None
            if target is None:
                raise UserError("give inputs as key=value (this workflow has no task input)")
            given[target] = " ".join(words)
        service = self.ctx.run_service
        prepared = await service.prepare(path, given, self.chat.cwd, self.warn)

        async def start(human: Any, emit: Any, stop: asyncio.Event) -> Any:
            return await service.start(prepared, human=human, emit=emit, stop=stop)

        await self._workflow_job(args[0], start)

    async def _cmd_resume(self, args: tuple[str, ...]) -> None:
        if not args:
            raise UserError("usage: /resume RUN")
        service = self.ctx.run_service

        async def start(human: Any, emit: Any, stop: asyncio.Event) -> Any:
            return await service.resume(args[0], human=human, emit=emit, stop=stop, warn=self.warn)

        await self._workflow_job(f"resume {args[0]}", start)

    async def _cmd_runs(self, _args: tuple[str, ...]) -> None:
        for run in self.ctx.store.runs.list(10):
            what = run.workflow or (run.input or {}).get("agent", "")
            self.say(f"  {run.id}  {run.kind:<8} {what!s:<16} {run.status}")

    async def _cmd_jobs(self, args: tuple[str, ...]) -> None:
        if args:
            job = self.jobs.all.get(int(args[0])) if args[0].isdigit() else None
            if job is None:
                raise UserError(f"no job {args[0]}")
            self.say(Text(f"job {job.id} {job.state}: {job.title}", style="bold"))
            for line in job.tail:
                self.say(line)
            return
        if not self.jobs.all:
            self.say("no jobs")
        for job in self.jobs.all.values():
            place = "background" if job.background else "foreground"
            self.say(f"  {job.id:>3}  {job.kind:<8} {job.state:<8} {place:<10} {job.title}")

    async def _cmd_kill(self, args: tuple[str, ...]) -> None:
        if not args or not args[0].isdigit():
            raise UserError("usage: /kill N (see /jobs)")
        if not self.jobs.stop(int(args[0])):
            raise UserError(f"job {args[0]} is not running")
        self.warn(f"stopping job {args[0]}...")

    async def _cmd_exit(self, _args: tuple[str, ...]) -> None:
        self.exit()


class _ScreenHuman:
    """Workflow questions (human nodes, escalation) asked on the chat screen."""

    def __init__(self, app: ChatApp) -> None:
        self._app = app

    async def ask(self, node_id: str, prompt: str) -> HumanAnswer | None:
        """Approve or reject, with an optional comment."""
        answer = await self._app._ask(f"[{node_id}] {prompt}", {"y": "approve", "n": "reject"})
        future: asyncio.Future[str] = asyncio.get_running_loop().create_future()

        def done(text: str | None) -> None:
            future.set_result(text or "")

        self._app.push_screen(Comment("Comment (optional)"), callback=done)
        comment = await future
        return HumanAnswer(approved=answer == "y", comment=comment)

    async def confirm(self, question: str) -> bool | None:
        """Ask a yes/no question."""
        return await self._app._ask(question, {"y": "yes", "n": "no"}) == "y"


def run_chat(context: AppContext, cwd: Path, agent: str | None, mode: Mode | None) -> None:
    """Open the chat screen until the person quits."""
    with contextlib.suppress(KeyboardInterrupt):
        ChatApp(context, cwd, agent, mode).run()
