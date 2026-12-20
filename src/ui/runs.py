"""Terminal output for workflow runs: live events, summaries, tables, graphs, watch."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from rich.console import Console, Group
from rich.live import Live
from rich.table import Table
from rich.text import Text
from rich.tree import Tree

from src.adapters.base import (
    AgentEvent,
    DoneEvent,
    ErrorEvent,
    PermissionDeniedEvent,
    SessionEvent,
    TextEvent,
    ToolCallEvent,
    Usage,
)
from src.engine.service import RunOutcome
from src.engine.spec import END, START, AgentNode, HumanNode, ShellNode, Workflow
from src.store.runs import NodeRun, Run
from src.store.store import Store
from src.ui.render import format_usage

_STATUS_STYLE = {
    "succeeded": "green",
    "running": "cyan",
    "waiting": "yellow",
    "pending": "dim",
    "failed": "red",
    "cancelled": "yellow",
}
_MAX_LINE = 400


def styled(status: str) -> Text:
    """Return a colored status word."""
    return Text(status, style=_STATUS_STYLE.get(status, ""))


def _short(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= _MAX_LINE else line[: _MAX_LINE - 1] + "…"


def describe_record(record: dict[str, Any]) -> Text | None:
    """One line for an engine record or an agent event (as logged), or ``None`` to skip."""
    kind = record.get("type")
    match kind:
        case "node_started":
            what = record.get("agent") or record.get("command") or record.get("kind", "")
            extra = " ".join(
                f"{k}={record[k]}" for k in ("model", "effort", "permissions") if record.get(k)
            )
            loop = f" round {record['round']}" if record.get("round") else ""
            retry = f" attempt {record['attempt']}" if record.get("attempt", 1) > 1 else ""
            return Text(f"started {what} {extra}{loop}{retry}".rstrip(), style="bold")
        case "node_finished":
            status = str(record.get("status"))
            error = f": {record['error']}" if record.get("error") else ""
            return Text(f"{status}{error}", style=_STATUS_STYLE.get(status, ""))
        case "text":
            return Text(_short(str(record.get("chunk", ""))))
        case "tool_call":
            return Text(f"-> {record.get('title')}", style="dim")
        case "permission_denied":
            return Text(f"refused by permission policy: {record.get('tool')}", style="yellow")
        case "edge":
            when = f" (when {record['when']})" if record.get("when") else ""
            return Text(f"edge {record.get('from')} -> {record.get('to')}{when}", style="dim")
        case "loop_limit":
            return Text(
                f"loop {record.get('edge')} reached max {record.get('max')} "
                f"-> {record.get('on_max')}",
                style="yellow",
            )
        case "lane_created":
            return Text(
                f"parallel branch {record.get('lane')} on {record.get('branch')}", style="dim"
            )
        case "lanes_merged":
            return Text(
                f"merged branch {record.get('from')} into {record.get('into')}", style="dim"
            )
        case "committed":
            return Text(f"commit {str(record.get('commit'))[:12]}", style="dim")
        case "human_question":
            return Text(f"asks you: {record.get('prompt')}", style="magenta")
        case "human_answer":
            verdict = "approved" if record.get("approved") else "rejected"
            return Text(f"you {verdict} {record.get('comment') or ''}".rstrip(), style="magenta")
        case "waiting":
            return Text("waiting for your answer (openagent resume)", style="yellow")
        case "escalation_asked":
            return Text(f"asked to escalate to {record.get('to')}", style="magenta")
        case "harness_limit":
            return Text(str(record.get("error")), style="red")
        case "context_compacted":
            return Text("continued in a fresh session with a compact summary", style="dim")
        case "transient_retry":
            return Text(f"retrying in {record.get('delay')}s", style="yellow")
        case "verification":
            return Text(f"check {record.get('command')} exited {record.get('exit_code')}")
        case "output_retry":
            return Text(
                f"output did not match schema, asking again: {record.get('problems')}",
                style="yellow",
            )
        case "done":
            usage = format_usage(Usage(**record["usage"])) if record.get("usage") else ""
            return Text(f"agent done {usage}".rstrip(), style="dim")
        case "error":
            return Text(f"error: {record.get('message')}", style="red")
        case "session":
            return Text(f"session {record.get('agent_session_id')}", style="dim")
        case "run_started" | "run_resumed" | "run_finished":
            return Text(str(kind).replace("_", " "), style="bold")
        case _:
            return None


def event_record(event: AgentEvent | dict[str, Any]) -> dict[str, Any]:
    """Return an agent event (or an engine record) as a log record."""
    if isinstance(event, dict):
        return event
    if isinstance(event, TextEvent):
        return {"type": "text", "chunk": event.chunk}
    if isinstance(event, ToolCallEvent):
        return {"type": "tool_call", "title": event.title}
    if isinstance(event, PermissionDeniedEvent):
        return {"type": "permission_denied", "tool": event.tool}
    if isinstance(event, SessionEvent):
        return {"type": "session", "agent_session_id": event.agent_session_id}
    if isinstance(event, ErrorEvent):
        return {"type": "error", "message": event.message}
    if isinstance(event, DoneEvent):
        return {"type": "done", "usage": asdict(event.usage) if event.usage else None}
    return {}


class WorkflowPrinter:
    """Prints every node's events live, prefixed with the node id (to stderr)."""

    def __init__(self, err: Console) -> None:
        self._err = err

    def __call__(self, node: str | None, event: AgentEvent | dict[str, Any]) -> None:
        """Print one event."""
        line = describe_record(event_record(event))
        if line is None:
            return
        prefix = Text(f"[{node}] ", style="cyan") if node else Text("")
        self._err.print(Text.assemble(prefix, line))


def print_run_outcome(console: Console, outcome: RunOutcome) -> None:
    """Print how a workflow run ended and what to do next."""
    status = outcome.status
    if status == "succeeded":
        console.print(Text(f"run {outcome.run_id} succeeded", style="green"))
    elif status == "waiting":
        console.print(Text(f"run {outcome.run_id} is waiting for your answer", style="yellow"))
    elif status == "cancelled":
        console.print(Text(f"run {outcome.run_id} cancelled", style="yellow"))
    else:
        console.print(Text(f"run {outcome.run_id} failed: {outcome.error}", style="red"))
    console.print(Text(f"branch {outcome.branch} · worktree {outcome.worktree}", style="dim"))
    if outcome.diff_stat:
        console.print(Text(outcome.diff_stat, style="dim"))
    console.print(Text(f"logs {outcome.run_dir}", style="dim"))
    if status == "succeeded":
        console.print(
            f"next: openagent merge {outcome.run_id}   or   openagent discard {outcome.run_id}"
        )
    elif status in ("waiting", "cancelled", "failed"):
        console.print(
            f"next: openagent resume {outcome.run_id}   or   openagent discard {outcome.run_id}"
        )


def runs_table(runs: Iterable[Run]) -> Table:
    """Render the ``openagent runs`` table."""
    table = Table(box=None, pad_edge=False, header_style="bold")
    for column in ("RUN", "KIND", "WHAT", "STATUS", "STARTED", "BRANCH"):
        table.add_column(column, overflow="fold")
    for run in runs:
        what = run.workflow if run.kind == "workflow" else (run.input or {}).get("agent", "")
        flags = " merged" if run.merged_at else " discarded" if run.discarded_at else ""
        table.add_row(
            run.id,
            run.kind,
            str(what),
            Text.assemble(styled(run.status), (flags, "dim")),
            run.started_at[:19].replace("T", " "),
            run.branch or "-",
        )
    return table


def nodes_table(node_runs: Iterable[NodeRun]) -> Table:
    """Every node run of a run."""
    table = Table(box=None, pad_edge=False, header_style="bold")
    for column in ("NODE", "ROUND", "TRY", "STATUS", "AGENT", "MODEL", "COMMIT", "ERROR"):
        table.add_column(column, overflow="fold")
    for nr in node_runs:
        table.add_row(
            nr.node_id,
            str(nr.loop_round),
            str(nr.attempt),
            styled(nr.status),
            nr.agent or "-",
            nr.model or "-",
            (nr.commit_sha or "-")[:10],
            nr.error or "",
        )
    return table


def graph_tree(workflow: Workflow) -> Tree:
    """Render the workflow as a tree of nodes and their outgoing edges."""
    tree = Tree(Text(workflow.name, style="bold"))
    for node_id in [START, *workflow.nodes]:
        node = workflow.nodes.get(node_id)
        if isinstance(node, AgentNode):
            detail = f"agent {node.agent or workflow.defaults.agent}" + (
                f" · {node.model}" if node.model else ""
            )
        elif isinstance(node, ShellNode):
            detail = f"shell: {node.run}"
        elif isinstance(node, HumanNode):
            detail = "human"
        else:
            detail = ""
        branch = tree.add(Text.assemble((node_id, "cyan"), (f"  {detail}", "dim")))
        for _, edge in workflow.outgoing(node_id):
            label = edge.to + (f"  when {edge.when}" if edge.when else "")
            if edge.loop:
                label += f"  (loop max {edge.loop.max}, on_max {edge.loop.on_max})"
            branch.add(label)
    return tree


def graph_mermaid(workflow: Workflow) -> str:
    """Render the workflow as a Mermaid flowchart."""
    lines = ["flowchart TB", f"    {START}((start))", f"    {END}((end))"]
    for node_id, node in workflow.nodes.items():
        if isinstance(node, AgentNode):
            lines.append(f'    {node_id}["{node_id}<br/>{node.agent or workflow.defaults.agent}"]')
        elif isinstance(node, ShellNode):
            lines.append(f'    {node_id}[["{node_id}<br/>shell"]]')
        else:
            lines.append(f'    {node_id}{{{{"{node_id}<br/>human"}}}}')
    for edge in workflow.edges:
        parts = [p for p in (edge.when, f"loop max {edge.loop.max}" if edge.loop else None) if p]
        label = f'|"{" / ".join(parts)}"|' if parts else ""
        lines.append(f"    {edge.from_} -->{label} {edge.to}")
    return "\n".join(lines)


def _last_lines(events_path: Path) -> dict[str, str]:
    last: dict[str, str] = {}
    if not events_path.exists():
        return last
    for raw in events_path.read_text(encoding="utf-8", errors="replace").splitlines()[-500:]:
        try:
            record = json.loads(raw)
        except json.JSONDecodeError:
            continue
        line = describe_record(record)
        if line is not None and record.get("node"):
            last[str(record["node"])] = line.plain
    return last


def watch_view(store: Store, run_id: str, events_path: Path) -> tuple[Group, bool]:
    """Render one frame of ``openagent watch``; the flag says whether the run is still active."""
    run = store.runs.get(run_id)
    if run is None:
        return Group(Text(f"no run {run_id}", style="red")), False
    latest: dict[str, NodeRun] = {}
    for nr in store.node_runs.list_by_run(run_id):
        latest[nr.node_id] = nr
    last = _last_lines(events_path)
    table = Table(box=None, pad_edge=False, header_style="bold")
    for column in ("NODE", "STATUS", "ROUND", "AGENT", "LAST"):
        table.add_column(column, overflow="ellipsis", no_wrap=True)
    for node_id, nr in latest.items():
        table.add_row(
            node_id, styled(nr.status), str(nr.loop_round), nr.agent or "-", last.get(node_id, "")
        )
    header = Text.assemble(
        (f"run {run.id} ", "bold"), styled(run.status), (f"  {run.workflow or ''}", "dim")
    )
    return Group(header, table), run.status == "running"


async def watch(
    store: Store, run_id: str, events_path: Path, refresh: float, console: Console
) -> None:
    """Redraw the run's node table until it stops running."""
    view, active = watch_view(store, run_id, events_path)
    with Live(view, console=console, refresh_per_second=max(1, int(1 / refresh))) as live:
        while active:
            await asyncio.sleep(refresh)
            view, active = watch_view(store, run_id, events_path)
            live.update(view)
