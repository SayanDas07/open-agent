"""Slash commands: parsing and the help list."""

from __future__ import annotations

import shlex
from dataclasses import dataclass

COMMANDS: dict[str, str] = {
    "help": "Show commands and keys",
    "agents": "List the agents you added",
    "agent": "Switch agent: /agent NAME (starts a new conversation)",
    "model": "List every agent's models, or set one: /model [AGENT] ID",
    "mode": "Show or set the mode: /mode plan|manual|auto",
    "new": "Start a new conversation with the same agent",
    "clear": "Clear the screen",
    "usage": "Tokens and cost reported per agent, and this conversation's context use",
    "compact": "Compact the conversation's history now",
    "memory": "Who keeps the memory: /memory openagent|agent",
    "autocompact": "With /memory agent: automatic rollover, /autocompact on|off",
    "workflows": "List workflows, and show how to create your own",
    "run": "Run a workflow in the background: /run NAME [task] [key=value ...]",
    "runs": "Recent runs",
    "resume": "Resume a workflow run in the background: /resume RUN",
    "jobs": "Background shell commands and workflow runs; /jobs N shows one",
    "kill": "Stop a background job: /kill N",
    "exit": "Quit",
}
"""Every command the chat knows. Any other /name is an error, never sent to the agent."""

KEYS: dict[str, str] = {
    "Enter": "Send the prompt (or run the /command, or the !shell command)",
    "Esc": "Stop the agent's current turn, or the running shell command",
    "Shift+Tab": "Cycle PLAN -> MANUAL -> AUTO",
    "Ctrl+B": "Run the typed !command in the background, or send the running one there",
    "Ctrl+C": "Clear the input; press twice on an empty input to quit",
    "Ctrl+D": "Quit",
}

CREATE_WORKFLOW: tuple[tuple[str, str], ...] = (
    ("!openagent init my-flow --from fix-tests", "copy a workflow to start from"),
    ("edit {folder}/my-flow.yaml", "inputs: values, nodes: steps, edges: what follows what"),
    ("!openagent validate my-flow", "names any mistake"),
    ("/run my-flow [task] [key=value ...]", "run it"),
)
"""How to create a workflow without leaving the chat, as (what to type, what it does)."""


@dataclass(frozen=True, slots=True)
class Command:
    """A parsed ``/name arg ...`` line."""

    name: str
    args: tuple[str, ...]


def parse_command(line: str) -> Command | None:
    """Parse a slash command; ``None`` when the line is not one.

    Raises
    ------
    ValueError
        When the arguments have unbalanced quotes.
    """
    stripped = line.strip()
    if not stripped.startswith("/") or stripped.startswith("//") or len(stripped) < 2:
        return None
    words = shlex.split(stripped[1:])
    return Command(words[0].lower(), tuple(words[1:])) if words else None


def split_pairs(args: tuple[str, ...]) -> tuple[list[str], dict[str, str]]:
    """Split ``a b key=value`` into positional words and key/value pairs."""
    words: list[str] = []
    pairs: dict[str, str] = {}
    for arg in args:
        key, sep, value = arg.partition("=")
        if sep and key.isidentifier():
            pairs[key] = value
        else:
            words.append(arg)
    return words, pairs
