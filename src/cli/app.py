"""The ``openagent`` commands. Kept thin: parsing and printing only."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import os
import signal
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.text import Text

from src.adapters.base import PermissionLevel
from src.adapters.outdated import UpdateAdvice
from src.adapters.process import worker_env
from src.cli.context import AppContext, build_context
from src.config.paths import SHIPPED_WORKFLOWS_DIR
from src.discovery.registration import (
    import_profile,
    probe_acp_command,
    profile_path,
    remove_profile,
    write_acp_profile,
)
from src.engine.service import RunOutcome
from src.engine.spec import find_workflow, list_workflows, load_workflow, resolve_workflow
from src.harness.exec_service import ExecRequest, ExecResult, SessionRef
from src.harness.run_folder import RunFolder
from src.tui.app import run_chat
from src.tui.modes import Mode
from src.ui.human import TerminalHuman
from src.ui.render import (
    LiveEventPrinter,
    agent_notes,
    agent_to_dict,
    agents_table,
    models_table,
    print_summary,
)
from src.ui.runs import (
    WorkflowPrinter,
    describe_record,
    graph_mermaid,
    graph_tree,
    nodes_table,
    print_run_outcome,
    runs_table,
    watch,
)
from src.utils.duration import parse_duration
from src.utils.errors import UserError, unknown_agent

EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_WAITING = 3
EXIT_CANCELLED = 130

app = typer.Typer(
    name="openagent",
    help="Chat with your coding agents, and run them as workers in workflows.",
    no_args_is_help=False,
    add_completion=False,
    pretty_exceptions_enable=False,
)


def _out() -> Console:
    return Console(highlight=False, soft_wrap=True)


def _err() -> Console:
    # soft_wrap: never break messages and paths mid-word; the terminal wraps.
    return Console(stderr=True, highlight=False, soft_wrap=True)


def _warn(message: str) -> None:
    _err().print(Text(f"warning: {message}", style="yellow"))


def _handle_errors[**P, R](func: Callable[P, R]) -> Callable[P, R]:
    """Turn expected errors into a one-line message and exit code 2."""

    @functools.wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return func(*args, **kwargs)
        except UserError as error:
            _err().print(Text(f"error: {error}", style="red"))
            raise typer.Exit(EXIT_USAGE) from error

    return wrapper


def _context(ctx: typer.Context) -> AppContext:
    """Return the invocation's AppContext, building it on first use.

    Tests inject a ready-made context through ``CliRunner.invoke(obj=...)``.
    """
    if not isinstance(ctx.obj, AppContext):
        try:
            ctx.obj = build_context()
        except UserError as error:
            _err().print(Text(f"error: {error}", style="red"))
            raise typer.Exit(EXIT_USAGE) from error
        ctx.call_on_close(ctx.obj.close)
    context: AppContext = ctx.obj
    return context


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"openagent {package_version('openagent')}")
        raise typer.Exit


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    _version: Annotated[
        bool,
        typer.Option(
            "--version", callback=_version_callback, is_eager=True, help="Show version and exit."
        ),
    ] = False,
) -> None:
    """Chat with your coding agents, and run them as workers in workflows.

    With no command, opens the chat (in a terminal).
    """
    if not sys.platform.startswith("linux"):
        _err().print(Text("error: openagent supports Linux only", style="red"))
        raise typer.Exit(EXIT_USAGE)
    if ctx.invoked_subcommand is None:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            typer.echo(ctx.get_help())
            return
        chat(ctx, None, None, None)


@app.command()
@_handle_errors
def chat(
    ctx: typer.Context,
    agent: Annotated[str | None, typer.Argument(help="Agent to talk to.")] = None,
    mode: Annotated[
        Mode | None,
        typer.Option("--mode", help="plan: look only · manual: ask before commands · auto."),
    ] = None,
    cwd: Annotated[Path | None, typer.Option("--cwd", "-C", help="Directory to work in.")] = None,
) -> None:
    """Open the interactive chat: prompts, /commands, !shell, modes (Shift+Tab)."""
    run_chat(_context(ctx), (cwd or Path.cwd()).expanduser().resolve(), agent, mode)


async def _with_ctrl_c[T](work: Callable[[asyncio.Event], Awaitable[T]]) -> T:
    """Run ``work(stop)``; the first Ctrl+C sets ``stop``, the second cancels outright."""
    err = _err()
    stop = asyncio.Event()
    task = asyncio.current_task()
    presses = 0

    def on_sigint() -> None:
        nonlocal presses
        presses += 1
        if presses == 1:
            err.print(Text("cancelling… (Ctrl+C again to force)", style="yellow"))
            stop.set()
        elif task is not None:
            task.cancel()

    loop = asyncio.get_running_loop()
    with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
        loop.add_signal_handler(signal.SIGINT, on_sigint)
    try:
        return await work(stop)
    finally:
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.remove_signal_handler(signal.SIGINT)


def _run_interruptible[T](work: Callable[[asyncio.Event], Awaitable[T]]) -> T:
    try:
        return asyncio.run(_with_ctrl_c(work))
    except (KeyboardInterrupt, asyncio.CancelledError):
        _err().print(Text("interrupted", style="yellow"))
        raise typer.Exit(EXIT_CANCELLED) from None


# ------------------------------------------------------------------ discovery


agents_app = typer.Typer(
    help="List, add and remove the agents openagent can use.",
    invoke_without_command=True,
    no_args_is_help=False,
)
app.add_typer(agents_app, name="agents")


@agents_app.callback(invoke_without_command=True)
@_handle_errors
def agents(
    ctx: typer.Context,
    refresh: Annotated[
        bool, typer.Option("--refresh", help="Probe the agents again instead of using the cache.")
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
) -> None:
    """List your agents: install and login status, version, models, effort levels."""
    if ctx.invoked_subcommand is not None:
        return
    statuses = asyncio.run(_context(ctx).discovery.list(refresh=refresh))
    if as_json:
        typer.echo(json.dumps([agent_to_dict(a) for a in statuses], indent=2))
        return
    out = _out()
    if not statuses:
        out.print("No agents yet. Add one:")
        out.print("  openagent agents add <name> -- <command that starts its ACP server>")
        out.print(
            "  openagent agents add <name> --file <profile.toml>   (e.g. from another machine)"
        )
        return
    out.print(agents_table(statuses))
    for note in [note for agent in statuses for note in agent_notes(agent)]:
        out.print(Text(note, style="yellow"))
    checked = min(a.checked_at for a in statuses)
    out.print(Text(f"checked {checked} · refresh with --refresh", style="dim"))


def _choose_mode(level: PermissionLevel, given: str | None, choices: list[str]) -> str | None:
    if given is not None:
        if given not in choices:
            offered = ", ".join(choices)
            raise UserError(f'no mode "{given}" for {level.value}; the agent offers: {offered}')
        return given
    if not sys.stdin.isatty():
        return None
    options = [*choices, "none"]
    answer = typer.prompt(
        f"Session mode for permission level '{level.value}' ({' / '.join(options)})",
        default="none",
    ).strip()
    if answer not in options:
        raise UserError(f'"{answer}" is not one of: {", ".join(options)}')
    return None if answer == "none" else answer


@agents_app.command("add")
@_handle_errors
def agents_add(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="Name you will use for the agent.")],
    command: Annotated[
        list[str] | None,
        typer.Argument(help="After --: the command that starts the agent's ACP server."),
    ] = None,
    file: Annotated[
        Path | None, typer.Option("--file", help="Import a profile file instead.")
    ] = None,
    read_mode: Annotated[
        str | None, typer.Option("--read-mode", help="Agent session mode for 'read'.")
    ] = None,
    edit_mode: Annotated[
        str | None, typer.Option("--edit-mode", help="Agent session mode for 'edit'.")
    ] = None,
    full_mode: Annotated[
        str | None, typer.Option("--full-mode", help="Agent session mode for 'full'.")
    ] = None,
    force: Annotated[bool, typer.Option("--force", help="Replace an existing agent.")] = False,
) -> None:
    """Add an agent: ask an ACP agent about itself, or import a profile file.

    Example: openagent agents add my-agent -- my-agent-cli acp
    """
    app_ctx = _context(ctx)
    paths, settings = app_ctx.paths, app_ctx.settings
    if bool(command) == bool(file):
        raise UserError("give either the ACP command (after --) or --file, not both or neither")
    target = profile_path(paths.profiles_dir, name, force=force)
    out = _out()
    if file is not None:
        profile = import_profile(target, name, file.expanduser())
        app_ctx.store.agents.delete(name)
        out.print(Text(f"added {profile.display_name} as {name!r} from {file}", style="green"))
        out.print(f"profile: {target}")
        out.print("check it: openagent agents --refresh")
        return
    assert command is not None  # noqa: S101 - checked above
    info = asyncio.run(
        probe_acp_command(
            command,
            worker_env(os.environ),
            paths.scratch_dir,
            settings.processes.probe_timeout,
            settings.processes.kill_grace,
            UpdateAdvice.from_settings(
                settings.updates.outdated_patterns, settings.updates.culprit_patterns
            ),
            name,
        )
    )
    mode_option = info.option("mode")
    choices = [c.value for c in mode_option.choices] if mode_option else []
    given = {
        PermissionLevel.READ: read_mode,
        PermissionLevel.EDIT: edit_mode,
        PermissionLevel.FULL: full_mode,
    }
    if not choices and any(given.values()):
        raise UserError(f"{info.name or name} reports no session modes")
    modes = {
        level: _choose_mode(level, given[level], choices) if choices else None for level in given
    }
    profile = write_acp_profile(target, name, command, info, modes, settings.acp_permissions)
    app_ctx.store.agents.delete(name)
    out.print(Text(f"added {profile.display_name} {info.version or ''} as {name!r}", style="green"))
    efforts = ", ".join(profile.efforts) or "none"
    out.print(f"models: {len(profile.models)} · effort levels: {efforts}")
    mapped = ", ".join(f"{lv.value}={m}" for lv, m in modes.items() if m) or "none"
    out.print(f"modes: {mapped}" + (f" (agent offers: {', '.join(choices)})" if choices else ""))
    out.print(f"profile: {target}")
    if not any(modes.values()):
        out.print(
            Text(
                "note: read and edit are enforced only when the agent asks before using a tool; "
                "set modes (--read-mode ...) or permission env in the profile if it does not",
                style="yellow",
            )
        )


@agents_app.command("remove")
@_handle_errors
def agents_remove(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="Agent name.")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask for confirmation.")] = False,
) -> None:
    """Remove an agent (deletes its profile file)."""
    app_ctx = _context(ctx)
    if not yes and not typer.confirm(f"Remove agent {name!r}?"):
        raise typer.Exit(EXIT_USAGE)
    path = remove_profile(app_ctx.paths.profiles_dir, name)
    app_ctx.store.agents.delete(name)
    _out().print(f"removed {name} ({path})")


@app.command()
@_handle_errors
def models(
    ctx: typer.Context,
    agent: Annotated[str, typer.Argument(help="Name of an agent you added.")],
    refresh: Annotated[bool, typer.Option("--refresh", help="Probe the agent again.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
) -> None:
    """Show an agent's models and the effort levels it accepts."""
    status = asyncio.run(_context(ctx).discovery.get(agent, refresh=refresh))
    if status is None:
        raise unknown_agent(agent, list(_context(ctx).registry))
    if not status.installed:
        raise UserError(f"{status.display_name} is not installed")
    if as_json:
        typer.echo(
            json.dumps(
                {
                    "agent": status.id,
                    "efforts": list(status.efforts),
                    "efforts_source": status.efforts_source,
                    "models": [asdict(m) for m in status.models],
                },
                indent=2,
            )
        )
        return
    out = _out()
    levels = ", ".join(status.efforts) or "none (no effort setting)"
    out.print(
        Text.assemble(("effort levels: ", "bold"), levels, (f"  ({status.efforts_source})", "dim"))
    )
    if not status.models:
        out.print(
            Text("this agent cannot list its models; any name is passed through", style="dim")
        )
    out.print(models_table(status))


# ------------------------------------------------------------------ exec


def _read_prompt(prompt: str | None) -> str:
    if prompt is not None and prompt != "-":
        return prompt
    if sys.stdin.isatty():
        raise UserError('no prompt given (pass it as an argument, or pipe it in with "-")')
    return sys.stdin.read()


@app.command("exec")
@_handle_errors
def exec_(
    ctx: typer.Context,
    agent: Annotated[str, typer.Argument(help="Name of an agent you added.")],
    prompt: Annotated[
        str | None, typer.Argument(help='The task. Omit or pass "-" to read it from stdin.')
    ] = None,
    model: Annotated[
        str | None, typer.Option("--model", "-m", help="Model id (see `openagent models`).")
    ] = None,
    effort: Annotated[
        str | None,
        typer.Option(
            "--effort", "-e", help="One of the agent's effort levels (see `openagent models`)."
        ),
    ] = None,
    permissions: Annotated[
        PermissionLevel | None,
        typer.Option(
            "--permissions",
            "-p",
            help="read: look only · edit: change files · full: anything. Default from config.",
        ),
    ] = None,
    session: Annotated[
        str | None, typer.Option("--session", "-s", help="Name for this run's session.")
    ] = None,
    continue_session: Annotated[
        str | None,
        typer.Option(
            "--continue-session",
            metavar="RUN[:NAME]",
            help="Continue a session from an earlier run instead of starting fresh.",
        ),
    ] = None,
    cwd: Annotated[
        Path | None, typer.Option("--cwd", "-C", help="Directory the agent works in.")
    ] = None,
    timeout: Annotated[
        str | None,
        typer.Option(
            "--timeout", help="Stop the agent after this long (e.g. 20m). Default from config."
        ),
    ] = None,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print only a JSON summary at the end.")
    ] = False,
) -> None:
    """Run one prompt on one agent, as a single-node run with a saved session."""
    app_ctx = _context(ctx)
    defaults = app_ctx.settings.exec
    session_name = session or defaults.session
    level = permissions or defaults.permissions
    request = ExecRequest(
        agent=agent,
        prompt=_read_prompt(prompt),
        cwd=(cwd or Path.cwd()).expanduser().resolve(),
        permissions=level,
        timeout=parse_duration(timeout) if timeout else defaults.timeout,
        session_name=session_name,
        model=model,
        effort=effort,
        continue_session=SessionRef.parse(continue_session, session_name)
        if continue_session
        else None,
    )
    if level is PermissionLevel.FULL:
        _warn(
            f"--permissions full lets the agent run any command in {request.cwd}; "
            "use `openagent run` for worktree isolation"
        )
    started = time.monotonic()
    err = _err()

    async def work(stop: asyncio.Event) -> ExecResult:
        return await app_ctx.exec_service.execute(
            request,
            on_event=None if as_json else LiveEventPrinter(err=err),
            confirm=TerminalHuman(err).confirm,
            warn=_warn,
            stop=stop,
        )

    result = _run_interruptible(work)
    if as_json:
        typer.echo(json.dumps({**asdict(result), "run_dir": str(result.run_dir)}, indent=2))
    else:
        print_summary(err, result, agent, time.monotonic() - started)
    if result.status == "cancelled":
        raise typer.Exit(EXIT_CANCELLED)
    if result.status == "failed":
        raise typer.Exit(EXIT_FAILED)


# ------------------------------------------------------------------ workflows


def _parse_pairs(pairs: list[str]) -> dict[str, str]:
    values: dict[str, str] = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not key:
            raise UserError(f'invalid input "{pair}" (expected key=value)')
        values[key.strip()] = value
    return values


def _finish_run(outcome: RunOutcome, as_json: bool) -> None:
    if as_json:
        data = asdict(outcome)
        typer.echo(
            json.dumps(
                {**data, "worktree": str(outcome.worktree), "run_dir": str(outcome.run_dir)},
                indent=2,
            )
        )
    else:
        print_run_outcome(_err(), outcome)
    codes = {"failed": EXIT_FAILED, "cancelled": EXIT_CANCELLED, "waiting": EXIT_WAITING}
    if outcome.status in codes:
        raise typer.Exit(codes[outcome.status])


@app.command()
@_handle_errors
def run(
    ctx: typer.Context,
    workflow: Annotated[
        str, typer.Argument(help="Workflow name (see `openagent workflows`) or path.")
    ],
    task: Annotated[
        str | None, typer.Argument(help="Value for the workflow's single required input.")
    ] = None,
    inputs: Annotated[
        list[str] | None,
        typer.Option("--input", "-i", help="Workflow input as key=value (repeatable)."),
    ] = None,
    cwd: Annotated[
        Path | None, typer.Option("--cwd", "-C", help="The repository to work on.")
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print only a JSON summary.")] = False,
) -> None:
    """Run a workflow on its own branch and worktree of your repository."""
    app_ctx = _context(ctx)
    path = find_workflow(workflow, app_ctx.paths.workflows_dir, SHIPPED_WORKFLOWS_DIR)
    given = _parse_pairs(inputs or [])
    if task is not None:
        spec = load_workflow(path).workflow
        required = [
            n for n, s in spec.inputs.items() if s.required and s.default is None and n not in given
        ]
        target = "task" if "task" in spec.inputs else required[0] if len(required) == 1 else None
        if target is None:
            raise UserError(
                "the positional value fills the input named task, or the single required input; "
                f"this workflow needs: {', '.join(required) or 'none'} (use -i key=value)"
            )
        given[target] = task
    err = _err()
    service = app_ctx.run_service

    async def work(stop: asyncio.Event) -> RunOutcome:
        prepared = await service.prepare(
            path, given, (cwd or Path.cwd()).expanduser().resolve(), _warn
        )
        return await service.start(
            prepared,
            human=TerminalHuman(err),
            emit=(lambda *_: None) if as_json else WorkflowPrinter(err),
            stop=stop,
        )

    _finish_run(_run_interruptible(work), as_json)


@app.command()
@_handle_errors
def resume(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(metavar="RUN", help="Run id.")],
    as_json: Annotated[bool, typer.Option("--json", help="Print only a JSON summary.")] = False,
) -> None:
    """Continue a cancelled, failed or waiting workflow run from its last checkpoint."""
    service = _context(ctx).run_service
    err = _err()

    async def work(stop: asyncio.Event) -> RunOutcome:
        return await service.resume(
            run_id,
            human=TerminalHuman(err),
            emit=(lambda *_: None) if as_json else WorkflowPrinter(err),
            stop=stop,
            warn=_warn,
        )

    _finish_run(_run_interruptible(work), as_json)


@app.command()
@_handle_errors
def cancel(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(metavar="RUN", help="Run id.")],
) -> None:
    """Stop a running workflow run (its state is kept for resume)."""
    _out().print(_context(ctx).run_service.cancel(run_id))


@app.command("watch")
@_handle_errors
def watch_(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(metavar="RUN", help="Run id.")],
) -> None:
    """Live view of a run's nodes, from any terminal."""
    app_ctx = _context(ctx)
    if app_ctx.store.runs.get(run_id) is None:
        raise UserError(f'no run "{run_id}"')
    events = app_ctx.paths.runs_dir / run_id / "events.jsonl"
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(watch(app_ctx.store, run_id, events, app_ctx.settings.watch.refresh, _out()))


@app.command()
@_handle_errors
def runs(
    ctx: typer.Context,
    limit: Annotated[int, typer.Option("--limit", "-n", min=1, help="How many runs to show.")] = 20,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
) -> None:
    """Run history, newest first."""
    history = _context(ctx).store.runs.list(limit)
    if as_json:
        typer.echo(
            json.dumps(
                [{k: v for k, v in asdict(r).items() if k != "state"} for r in history], indent=2
            )
        )
        return
    _out().print(runs_table(history))


@app.command()
@_handle_errors
def show(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(metavar="RUN", help="Run id.")],
) -> None:
    """Show a run's details and every node it ran."""
    app_ctx = _context(ctx)
    found = app_ctx.store.runs.get(run_id)
    if found is None:
        raise UserError(f'no run "{run_id}"')
    out = _out()
    out.print(Text.assemble(("run ", "bold"), found.id, "  ", (found.status, "bold")))
    for label, value in (
        ("workflow", found.workflow),
        ("repo", found.repo),
        ("branch", found.branch),
        ("worktree", found.worktree),
        ("started", found.started_at),
        ("ended", found.ended_at),
        ("error", found.error),
        ("merged", found.merged_at),
        ("discarded", found.discarded_at),
    ):
        if value:
            out.print(Text.assemble((f"{label}: ", "dim"), str(value)))
    out.print(nodes_table(app_ctx.store.node_runs.list_by_run(run_id)))


@app.command()
@_handle_errors
def logs(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(metavar="RUN", help="Run id.")],
    node: Annotated[str | None, typer.Option("--node", help="Only this node's events.")] = None,
    raw: Annotated[bool, typer.Option("--raw", help="Print the JSON lines as stored.")] = False,
) -> None:
    """Print a run's event log."""
    app_ctx = _context(ctx)
    try:
        folder = RunFolder.open(app_ctx.paths.runs_dir, run_id)
    except FileNotFoundError as error:
        raise UserError(f'no run folder for "{run_id}"') from error
    if not folder.events_path.exists():
        return
    out = _out()
    for line in folder.events_path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if node and record.get("node") != node:
            continue
        if raw:
            typer.echo(line)
            continue
        described = describe_record(record)
        if described is not None:
            prefix = f"{record['ts'][11:19]} " + (
                f"[{record['node']}] " if record.get("node") else ""
            )
            out.print(Text.assemble((prefix, "dim"), described))


@app.command()
@_handle_errors
def workflows(ctx: typer.Context) -> None:
    """List available workflows (yours first, then the shipped library)."""
    app_ctx = _context(ctx)
    out = _out()
    for name, path in list_workflows(app_ctx.paths.workflows_dir, SHIPPED_WORKFLOWS_DIR):
        try:
            description = load_workflow(path).workflow.description or ""
        except UserError:
            description = "(invalid: run `openagent validate` for details)"
        source = "yours" if path.parent == app_ctx.paths.workflows_dir else "library"
        out.print(Text.assemble((f"{name:<18}", "cyan"), (f"{source:<8}", "dim"), description))


@app.command()
@_handle_errors
def validate(
    ctx: typer.Context,
    workflow: Annotated[str, typer.Argument(help="Workflow name or path.")],
    check_agents: Annotated[
        bool, typer.Option("--agents/--no-agents", help="Also check agents, models and efforts.")
    ] = True,
    inputs: Annotated[
        list[str] | None,
        typer.Option("--input", "-i", help="Inputs (key=value) choosing agents and models."),
    ] = None,
) -> None:
    """Check a workflow without running it."""
    app_ctx = _context(ctx)
    loaded = load_workflow(
        find_workflow(workflow, app_ctx.paths.workflows_dir, SHIPPED_WORKFLOWS_DIR)
    )
    if check_agents:
        given = _parse_pairs(inputs or [])
        values = {**{n: s.default for n, s in loaded.workflow.inputs.items()}, **given}
        try:
            resolved = resolve_workflow(loaded.workflow, values)
        except UserError as error:
            _warn(f"agents not checked: {error}")
        else:
            asyncio.run(app_ctx.run_service.check_agents(resolved, _warn))
    _out().print(Text(f"{loaded.workflow.name}: valid ({loaded.path})", style="green"))


@app.command()
@_handle_errors
def graph(
    ctx: typer.Context,
    workflow: Annotated[str, typer.Argument(help="Workflow name or path.")],
    mermaid: Annotated[bool, typer.Option("--mermaid", help="Print a Mermaid flowchart.")] = False,
) -> None:
    """Draw a workflow's graph."""
    app_ctx = _context(ctx)
    loaded = load_workflow(
        find_workflow(workflow, app_ctx.paths.workflows_dir, SHIPPED_WORKFLOWS_DIR)
    )
    if mermaid:
        typer.echo(graph_mermaid(loaded.workflow))
    else:
        _out().print(graph_tree(loaded.workflow))


@app.command()
@_handle_errors
def init(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="Name of the new workflow.")],
    template: Annotated[
        str, typer.Option("--from", help="Library workflow to start from.")
    ] = "feature-build",
    force: Annotated[bool, typer.Option("--force", help="Overwrite an existing file.")] = False,
) -> None:
    """Create your own workflow from a library template (in ~/.config/openagent/workflows)."""
    app_ctx = _context(ctx)
    source = find_workflow(template, app_ctx.paths.workflows_dir, SHIPPED_WORKFLOWS_DIR)
    if not name.replace("-", "").replace("_", "").isalnum():
        raise UserError(f'invalid workflow name "{name}" (letters, digits, - and _)')
    target = app_ctx.paths.workflows_dir / f"{name}.yaml"
    if target.exists() and not force:
        raise UserError(f"{target} already exists (use --force to overwrite)")
    target.parent.mkdir(parents=True, exist_ok=True)
    text = source.read_text(encoding="utf-8")
    original = load_workflow(source).workflow.name
    target.write_text(text.replace(f"name: {original}", f"name: {name}", 1), encoding="utf-8")
    _out().print(f'created {target}\nedit it, then: openagent run {name} "<task>"')


@app.command()
@_handle_errors
def merge(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(metavar="RUN", help="Run id.")],
) -> None:
    """Merge a succeeded run's branch into the branch it started from. Never automatic."""
    _out().print(asyncio.run(_context(ctx).run_service.merge(run_id)))


@app.command()
@_handle_errors
def discard(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(metavar="RUN", help="Run id.")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask for confirmation.")] = False,
) -> None:
    """Delete a run's branches and worktrees (its logs are kept)."""
    service = _context(ctx).run_service
    found = service.get_workflow_run(run_id)
    if not yes and not typer.confirm(
        f"Delete branch {found.branch} and the worktrees of run {run_id}?"
    ):
        raise typer.Exit(EXIT_USAGE)
    _out().print(asyncio.run(service.discard(run_id)))
