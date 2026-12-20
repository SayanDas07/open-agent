"""The common contract every agent adapter implements.

The engine, harness and UI only ever see these types, so they never contain
agent-specific code. Adapters themselves are generic too: everything they know
about a particular agent comes from its profile (``src/profiles/<id>.toml``).
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

EFFORT_PATTERN = r"^[a-z][a-z0-9_-]*$"
"""Shape of an effort level name. The levels themselves come from each agent."""

MODEL_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]*$"
"""Shape of a model id (e.g. ``large``, ``model-2.5``, ``provider/model``)."""

SESSION_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"
"""Shape of an agent session id before it may reach argv or JSON-RPC."""

_EFFORT_RE = re.compile(EFFORT_PATTERN)


def is_valid_effort_name(value: str) -> bool:
    """Return whether ``value`` is shaped like an effort level (e.g. ``high``, ``xhigh``)."""
    return bool(_EFFORT_RE.fullmatch(value))


Confirm = Callable[[str], Awaitable[bool | None]]
ToolName = Literal["search_lines", "replace_line"]


class PermissionLevel(StrEnum):
    """What a node may do.

    - ``read``: read files only. No edits, no commands, no network.
    - ``edit``: read and edit files. No commands, no network.
    - ``full``: everything the agent can do, without asking.
    """

    READ = "read"
    EDIT = "edit"
    FULL = "full"


Source = Literal["profile", "live", "config"]
"""Where a piece of agent information came from: the agent's profile, the agent
itself at detection time, or user config."""


@dataclass(frozen=True, slots=True)
class ModelInfo:
    """A model an agent offers.

    Attributes
    ----------
    id
        The value passed to the agent's model setting (alias or full name).
    efforts
        Effort levels this model accepts, in the agent's own names. ``None``
        means "whatever the agent as a whole supports".
    source
        Where the entry came from.
    description
        Optional human-readable description.
    """

    id: str
    efforts: tuple[str, ...] | None = None
    source: Source = "profile"
    description: str | None = None


@dataclass(frozen=True, slots=True)
class AgentCapabilities:
    """Features an agent supports, used to validate workflows before they run."""

    session_resume: bool
    effort_control: bool


@dataclass(frozen=True, slots=True)
class AuthOk:
    """The agent is logged in."""

    method: str | None = None
    state: Literal["ok"] = field(default="ok", init=False)


@dataclass(frozen=True, slots=True)
class AuthLoggedOut:
    """The agent is installed but not logged in."""

    state: Literal["logged_out"] = field(default="logged_out", init=False)


@dataclass(frozen=True, slots=True)
class AuthUnknown:
    """The login state could not be determined."""

    reason: str
    state: Literal["unknown"] = field(default="unknown", init=False)


AuthStatus = AuthOk | AuthLoggedOut | AuthUnknown


@dataclass(frozen=True, slots=True)
class AgentInfo:
    """What discovery learned about one installed agent.

    Attributes
    ----------
    efforts
        Effort levels the agent accepts, in its own names and order (lowest
        first). Empty when the agent has no effort setting.
    efforts_source
        Whether ``efforts`` was read from the agent itself or comes from its
        profile.
    """

    id: str
    display_name: str
    binary_path: str
    version: str | None
    auth: AuthStatus
    models: tuple[ModelInfo, ...]
    capabilities: AgentCapabilities
    efforts: tuple[str, ...] = ()
    efforts_source: Source = "profile"


def supported_efforts(agent_efforts: tuple[str, ...], model: ModelInfo | None) -> tuple[str, ...]:
    """Return the effort levels valid for ``model`` (or for the agent when no model is chosen)."""
    if model is not None and model.efforts is not None:
        return model.efforts
    return agent_efforts


@dataclass(frozen=True, slots=True)
class SessionOptions:
    """How a session runs.

    Attributes
    ----------
    cwd
        Working directory the agent runs in.
    permissions
        What the agent may do.
    model
        Model id; ``None`` means the agent's own default.
    effort
        Effort level in the agent's own names; ``None`` means the agent's
        default.
    label
        Optional name shown in the agent's own session list.
    confirm
        Asks the person whether a tool may run; ``None`` means nobody can answer.
    confirm_kinds
        Tool kinds that need that answer even though the level allows them
        (MANUAL mode asks before commands; AUTO asks about nothing).
    """

    cwd: Path
    permissions: PermissionLevel
    model: str | None = None
    effort: str | None = None
    label: str | None = None
    confirm: Confirm | None = None
    confirm_kinds: tuple[str, ...] = ()
    tools: tuple[ToolName, ...] = ()
    tool_capture_chars: int | None = None


@dataclass(slots=True, eq=False)
class SessionHandle:
    """One agent conversation.

    Adapters update ``agent_session_id`` and ``established`` as they learn
    about the session from the agent. Handles compare by identity.

    Attributes
    ----------
    agent_id
        The adapter that owns the session.
    options
        How the session runs.
    agent_session_id
        The agent's own session ID. May be unknown until a prompt starts.
    established
        True once the agent has persisted the conversation, so it can be
        resumed.
    """

    agent_id: str
    options: SessionOptions
    agent_session_id: str | None = None
    established: bool = False


@dataclass(frozen=True, slots=True)
class Usage:
    """Resource use as reported by the agent. Every field is optional."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    cost_usd: float | None = None
    duration_ms: int | None = None
    turns: int | None = None


@dataclass(frozen=True, slots=True)
class SessionEvent:
    """The agent reported (or confirmed) its session ID."""

    agent_session_id: str
    model: str | None = None
    type: Literal["session"] = field(default="session", init=False)


@dataclass(frozen=True, slots=True)
class TextEvent:
    """Text the agent wrote for the user."""

    chunk: str
    type: Literal["text"] = field(default="text", init=False)


@dataclass(frozen=True, slots=True)
class ToolCallEvent:
    """The agent called a tool."""

    title: str
    detail: Any = None
    type: Literal["tool_call"] = field(default="tool_call", init=False)


@dataclass(frozen=True, slots=True)
class PermissionDeniedEvent:
    """A tool call was refused by the permission policy."""

    tool: str
    detail: Any = None
    type: Literal["permission_denied"] = field(default="permission_denied", init=False)


@dataclass(frozen=True, slots=True)
class DoneEvent:
    """Terminal: the prompt finished successfully."""

    stop_reason: str
    result: str | None = None
    usage: Usage | None = None
    type: Literal["done"] = field(default="done", init=False)


@dataclass(frozen=True, slots=True)
class ErrorEvent:
    """Terminal: the prompt failed or was cancelled."""

    message: str
    cancelled: bool = False
    retryable: bool = False
    type: Literal["error"] = field(default="error", init=False)


@dataclass(frozen=True, slots=True)
class ContextEvent:
    """How full the agent's context window is, as the agent reports it."""

    used: int
    size: int | None = None
    type: Literal["context"] = field(default="context", init=False)


@dataclass(frozen=True, slots=True)
class AgentCommandsEvent:
    """Slash commands the agent itself offers (e.g. its own compaction)."""

    names: tuple[str, ...]
    type: Literal["agent_commands"] = field(default="agent_commands", init=False)


AgentEvent = (
    SessionEvent
    | TextEvent
    | ToolCallEvent
    | PermissionDeniedEvent
    | ContextEvent
    | AgentCommandsEvent
    | DoneEvent
    | ErrorEvent
)
"""The normalized event stream.

Contract: a ``prompt()`` stream always ends with exactly one terminal event,
either :class:`DoneEvent` or :class:`ErrorEvent`, and yields nothing after it.
"""

TerminalEvent = DoneEvent | ErrorEvent

RawLineCallback = Callable[[str, Literal["stdout", "stderr"]], None]
"""Receives every raw output line from the agent process, for debugging."""


def is_terminal(event: AgentEvent) -> bool:
    """Return whether ``event`` ends a prompt stream."""
    return isinstance(event, DoneEvent | ErrorEvent)


class AgentAdapter(ABC):
    """Drives one installed coding agent.

    Attributes
    ----------
    id
        The name the user gave the agent when adding it.
    display_name
        Human-readable name.
    login_hint
        Command that logs the user in, shown when auth is missing.
    verified_version
        The agent version the profile was checked against, if any.
    """

    id: str
    display_name: str
    login_hint: str
    verified_version: str | None

    @abstractmethod
    async def detect(self) -> AgentInfo | None:
        """Probe the agent.

        Returns
        -------
        AgentInfo or None
            ``None`` when the agent is not installed.
        """

    @abstractmethod
    async def start_session(self, options: SessionOptions) -> SessionHandle:
        """Create a handle for a new conversation. Nothing runs until :meth:`prompt`."""

    @abstractmethod
    async def resume(self, agent_session_id: str, options: SessionOptions) -> SessionHandle:
        """Create a handle that continues an existing conversation.

        Raises
        ------
        ValueError
            If ``agent_session_id`` is not a valid ID for this agent.
        """

    @abstractmethod
    def prompt(
        self, session: SessionHandle, text: str, on_raw: RawLineCallback | None = None
    ) -> AsyncGenerator[AgentEvent, None]:
        """Send ``text`` and stream events until a terminal event.

        Consumers should close the iterator (``contextlib.aclosing``) so the
        agent process is cleaned up if they stop early.
        """

    @abstractmethod
    async def cancel(self, session: SessionHandle) -> None:
        """Stop the in-flight prompt, if any.

        The prompt stream then ends with a cancelled :class:`ErrorEvent`.
        """


AdapterRegistry = Mapping[str, AgentAdapter]
"""Adapters by id."""
