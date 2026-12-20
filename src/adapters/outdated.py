"""Tell the user when an agent, or the ACP bridge in front of it, is out of date.

openagent ships no agent knowledge, so it recognises the problem in two generic
ways: the agent answers ``initialize`` with a different ACP protocol version, or
an error matches one of the configured wordings (``[updates] outdated_patterns``).
The advice names the agent (what it reported when it was added, and your name
for it), the part that is too old when the error says so, and the command to
update and re-add it.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterable, Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AgentRef:
    """The agent a message is about."""

    id: str
    command: Sequence[str]
    name: str | None = None
    """The name the agent reported, when known."""
    version: str | None = None
    """The version the agent reported, when known."""

    @property
    def label(self) -> str:
        """For example ``Some Agent 1.2.0 (added as 'mine')``."""
        if self.name is None or self.name == self.id:
            return f"{self.id} {self.version}" if self.version else self.id
        reported = f"{self.name} {self.version}" if self.version else self.name
        return f"{reported} (added as {self.id!r})"


@dataclass(frozen=True, slots=True)
class UpdateAdvice:
    """Recognise version problems and explain how to fix them."""

    patterns: tuple[re.Pattern[str], ...] = ()
    culprit_patterns: tuple[re.Pattern[str], ...] = ()
    """Patterns with a ``what`` group naming the part that must be newer."""

    @classmethod
    def from_settings(cls, patterns: Iterable[str], culprits: Iterable[str]) -> UpdateAdvice:
        """Compile case-insensitive patterns (already validated by settings)."""
        return cls(
            tuple(re.compile(p, re.IGNORECASE) for p in patterns),
            tuple(re.compile(p, re.IGNORECASE) for p in culprits),
        )

    def matches(self, text: str) -> bool:
        """Return whether ``text`` reads like a version problem."""
        return any(p.search(text) for p in self.patterns)

    def culprit(self, text: str) -> str | None:
        """Return the part the error says must be newer, if it names one."""
        for pattern in self.culprit_patterns:
            found = pattern.search(text)
            if found and found.groupdict().get("what"):
                return found.group("what").strip().rstrip(".,;:!") or None
        return None

    def for_error(self, text: str, agent: AgentRef) -> str | None:
        """Advice for an error message, or ``None`` when it is not about versions."""
        if not self.matches(text):
            return None
        return f"Version problem with {agent.label}.\n" + update_steps(agent, self.culprit(text))

    def annotate(self, text: str, agent: AgentRef) -> str:
        """``text``, followed by the advice when it is about versions."""
        advice = self.for_error(text, agent)
        return f"{text}\n{advice}" if advice else text


def update_steps(agent: AgentRef, culprit: str | None = None) -> str:
    """How to update an agent or its bridge and refresh its profile."""
    shown = shlex.join(agent.command)
    first = (
        f"  1. The error says {culprit} must be newer: update {culprit} to its latest release.\n"
        if culprit
        else "  1. Update the agent's own CLI to its latest release.\n"
    )
    return (
        first + f"  2. Update the ACP server you added for {agent.id} (`{shown}`), in case it is a "
        "separate bridge. If the command runs a package (for example through npx, uvx or "
        "pipx), ask for a newer version, such as NAME@latest.\n"
        f"  3. Refresh the profile: openagent agents add {agent.id} --force -- {shown}"
    )


def protocol_problem(reported: object, ours: int, agent: AgentRef) -> str | None:
    """Explain an ACP protocol version mismatch, or ``None`` when they agree.

    An agent answers ``initialize`` with the version it will speak. An older
    number means the agent or its bridge needs updating; a newer one means
    openagent does.
    """
    if not isinstance(reported, int) or isinstance(reported, bool) or reported == ours:
        return None
    if reported < ours:
        return (
            f"{agent.label} is out of date: it speaks ACP version {reported}, "
            f"openagent needs version {ours}.\n" + update_steps(agent)
        )
    return (
        f"{agent.label} speaks ACP version {reported}, newer than openagent's {ours}: "
        "openagent is out of date. Upgrade it: pip install -U -r requirements.txt"
    )
