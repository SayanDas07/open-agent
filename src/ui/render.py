"""Terminal output.

The agent's answer goes to stdout as plain text, so ``openagent exec ... > out.md``
captures exactly the answer. Progress, tool calls and summaries go to stderr.
"""

from __future__ import annotations

import sys
from dataclasses import asdict
from typing import Any, TextIO

from rich.console import Console
from rich.table import Table
from rich.text import Text

from src.adapters.base import (
    AgentEvent,
    AuthLoggedOut,
    AuthOk,
    AuthUnknown,
    PermissionDeniedEvent,
    SessionEvent,
    TextEvent,
    ToolCallEvent,
    Usage,
)
from src.discovery.service import AgentStatus
from src.harness.exec_service import ExecResult
from src.utils.duration import format_duration


def status_label(agent: AgentStatus) -> Text:
    """Return a short, colored readiness label."""
    if not agent.installed:
        if isinstance(agent.auth, AuthUnknown):
            return Text("detection failed", style="red")
        return Text("not installed", style="dim")
    match agent.auth:
        case AuthOk():
            return Text("ready", style="green")
        case AuthLoggedOut():
            return Text("not logged in", style="yellow")
        case _:
            return Text("auth unknown", style="yellow")


def agents_table(agents: list[AgentStatus]) -> Table:
    """Render the ``openagent agents`` table."""
    table = Table(box=None, pad_edge=False, header_style="bold")
    for column in ("AGENT", "STATUS", "VERSION", "MODELS", "EFFORTS", "PATH"):
        table.add_column(column, overflow="fold")
    for agent in agents:
        table.add_row(
            agent.id,
            status_label(agent),
            agent.version or "-",
            str(len(agent.models)) if agent.installed else "-",
            ", ".join(agent.efforts) or "-",
            agent.binary_path or "-",
        )
    return table


def agent_notes(agent: AgentStatus) -> list[str]:
    """Return hints worth printing under the table for one agent."""
    notes = []
    if isinstance(agent.auth, AuthLoggedOut):
        notes.append(f"{agent.id}: log in with `{agent.login_hint}`")
    elif isinstance(agent.auth, AuthUnknown) and agent.installed:
        notes.append(f"{agent.id}: {agent.auth.reason}")
    if agent.installed and agent.verified_version is None:
        notes.append(f"{agent.id}: profile not verified against a real install; check it works")
    elif agent.installed and agent.version and agent.version != agent.verified_version:
        notes.append(
            f"{agent.id}: profile verified with {agent.verified_version}, installed {agent.version}"
        )
    return notes


def models_table(agent: AgentStatus) -> Table:
    """Render the ``openagent models <agent>`` table."""
    table = Table(box=None, pad_edge=False, header_style="bold")
    for column in ("MODEL", "EFFORTS", "SOURCE", "DESCRIPTION"):
        table.add_column(column, overflow="fold")
    for model in agent.models:
        efforts = ", ".join(model.efforts) if model.efforts is not None else "(agent levels)"
        table.add_row(model.id, efforts, model.source, model.description or "")
    return table


def agent_to_dict(agent: AgentStatus) -> dict[str, Any]:
    """Return a JSON-ready view of an agent."""
    data = asdict(agent)
    data["installed"] = agent.installed
    data["ready"] = agent.ready
    return data


def format_usage(usage: Usage | None) -> str:
    """Return e.g. ``1.2k in · 340 out · 3 turns``; empty when nothing is known."""
    if usage is None:
        return ""

    def compact(n: int) -> str:
        return f"{n / 1000:.1f}k" if n >= 1000 else str(n)

    parts = []
    if usage.input_tokens is not None:
        cached = (usage.cache_read_tokens or 0) + (usage.cache_write_tokens or 0)
        parts.append(f"{compact(usage.input_tokens + cached)} in")
    if usage.output_tokens is not None:
        parts.append(f"{compact(usage.output_tokens)} out")
    if usage.turns is not None:
        parts.append(f"{usage.turns} turn{'s' if usage.turns != 1 else ''}")
    return " · ".join(parts)


class LiveEventPrinter:
    """Prints agent events as they stream in."""

    def __init__(self, stdout: TextIO | None = None, err: Console | None = None) -> None:
        self._stdout = stdout or sys.stdout
        self._err = err or Console(stderr=True, highlight=False, soft_wrap=True)
        self._wrote_text = False

    def __call__(self, event: AgentEvent) -> None:
        """Print one event."""
        match event:
            case TextEvent(chunk=chunk):
                if self._wrote_text:
                    self._stdout.write("\n")
                self._stdout.write(chunk if chunk.endswith("\n") else chunk + "\n")
                self._stdout.flush()
                self._wrote_text = True
            case ToolCallEvent(title=title):
                self._err.print(Text(f"→ {title}", style="dim"))
            case PermissionDeniedEvent(tool=tool):
                self._err.print(Text(f"✗ denied by permission policy: {tool}", style="yellow"))
            case SessionEvent(agent_session_id=session_id, model=model):
                detail = f" ({model})" if model else ""
                self._err.print(Text(f"session {session_id}{detail}", style="dim"))
            case _:
                pass


def print_summary(console: Console, result: ExecResult, agent: str, elapsed: float) -> None:
    """Print how the run ended, and how to continue it."""
    details = " · ".join(
        part for part in (format_duration(elapsed), format_usage(result.usage)) if part
    )
    if result.status == "succeeded":
        console.print(Text(f"✓ done · {details}", style="green"))
    elif result.status == "cancelled":
        console.print(Text(f"■ cancelled · {details}", style="yellow"))
    else:
        console.print(Text(f"✗ failed: {result.error}", style="red"))
    console.print(Text(f"run {result.run_id} · logs {result.run_dir}", style="dim"))
    if result.agent_session_id:
        console.print(
            Text(
                f"continue: openagent exec {agent} --continue-session "
                f'{result.run_id}:{result.session_name} "<prompt>"',
                style="dim",
            )
        )
