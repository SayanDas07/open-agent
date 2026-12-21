"""User settings: shipped defaults (``defaults.toml``) overlaid with ``config.toml``.

Example ``~/.config/openagent/config.toml``::

    [exec]
    timeout = "45m"

    [agents.my-agent]                   # an agent you added with `openagent agents add`
    binary = "/opt/my-agent/bin/agent"  # optional; defaults to the profile's binary on PATH
    efforts = ["low", "high"]           # optional; replaces the levels in the profile

    [[agents.my-agent.models]]          # added to, or overriding, the profile's models
    id = "big-model-2"
    efforts = ["high"]

Every field is required in the model: the defaults live in ``defaults.toml``,
not in Python code.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, field_validator

from src.adapters.base import EFFORT_PATTERN, MODEL_ID_PATTERN, PermissionLevel
from src.utils.duration import parse_duration
from src.utils.errors import UserError

DEFAULTS_FILE = Path(__file__).with_name("defaults.toml")

EffortName = Annotated[str, Field(pattern=EFFORT_PATTERN)]
EffortList = Annotated[tuple[EffortName, ...], Field(min_length=1)]


def _seconds(value: Any) -> Any:
    return parse_duration(value) if isinstance(value, str) else value


Seconds = Annotated[float, BeforeValidator(_seconds), Field(gt=0)]
"""A duration written as ``20m`` / ``90s`` / ``500ms``, stored in seconds."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ModelSettings(_Strict):
    """A model entry added through config."""

    id: Annotated[str, Field(pattern=MODEL_ID_PATTERN)]
    description: str | None = None
    efforts: EffortList | None = None
    """Levels this model accepts; ``None`` inherits the agent's levels."""


class AgentSettings(_Strict):
    """Per-agent overrides on top of the agent's profile."""

    binary: Annotated[str, Field(min_length=1)] | None = None
    efforts: EffortList | None = None
    """Replaces the agent-level effort levels detected from the agent."""
    models: tuple[ModelSettings, ...] = ()


class ExecSettings(_Strict):
    """Defaults for ``openagent exec``."""

    timeout: Seconds
    permissions: PermissionLevel
    session: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]


class RunSettings(_Strict):
    """Defaults and limits for workflow runs."""

    node_timeout: Seconds
    permissions: PermissionLevel
    retries: Annotated[int, Field(ge=0)]
    max_parallel: Annotated[int, Field(ge=1)]
    shell: Annotated[tuple[str, ...], Field(min_length=1)]
    capture_bytes: Annotated[int, Field(ge=1024)]
    structured_output_retries: Annotated[int, Field(ge=0)]
    branch_prefix: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")]
    commit_name: Annotated[str, Field(min_length=1)]
    commit_email: Annotated[str, Field(min_length=3)]
    lock_timeout: Seconds


class ProcessSettings(_Strict):
    """Timing for agent processes."""

    probe_timeout: Seconds
    kill_grace: Seconds


class StorageSettings(_Strict):
    """SQLite tuning."""

    busy_timeout: Seconds


class WatchSettings(_Strict):
    """``openagent watch`` behaviour."""

    refresh: Seconds


class AcpPermissionSettings(_Strict):
    """Tool kinds approved per level in profiles written for ACP agents."""

    read: tuple[str, ...]
    edit: tuple[str, ...]
    full: tuple[str, ...]


class ConfirmSettings(_Strict):
    """Tool kinds you are asked about at each permission level (when the agent asks)."""

    read: tuple[str, ...]
    edit: tuple[str, ...]
    full: tuple[str, ...]

    def kinds(self, level: PermissionLevel) -> tuple[str, ...]:
        """Return the kinds that need your answer at ``level``."""
        return tuple(getattr(self, level.value))


class HarnessSettings(_Strict):
    """Agent-neutral controls at the ACP boundary (not the worker's LLM loop)."""

    capture_chars: Annotated[int, Field(ge=1024)]
    max_tool_calls: Annotated[int, Field(ge=1)]
    repeat_limit: Annotated[int, Field(ge=2)]
    max_reported_tokens: Annotated[int, Field(ge=0)]
    """0 means no limit."""
    max_reported_cost_usd: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    """0 means no limit."""
    transient_retries: Annotated[int, Field(ge=0, le=10)]
    retry_backoff: Seconds
    retry_backoff_max: Seconds
    max_node_starts: Annotated[int, Field(ge=1)]
    max_turns: Annotated[int, Field(ge=1)]
    max_runtime: Seconds
    context_tokens: Annotated[int, Field(ge=1024)]
    """Context window assumed only when the agent does not report its own."""
    memory: Literal["openagent", "agent"]
    """Who keeps a conversation's memory.

    ``openagent``: every prompt starts a fresh agent session and carries the
    history openagent keeps, which openagent also compacts. ``agent``: the agent
    keeps its own session; openagent only records it.
    """
    history_share: Annotated[float, Field(ge=0.1, le=0.6)]
    """With ``memory = "openagent"``: the part of the window the history may fill."""
    autocompact: bool
    """With ``memory = "agent"``: roll a session over with excerpts when it is full."""
    compact_at: Annotated[float, Field(ge=0.60, le=0.75)]
    summary_chars: Annotated[int, Field(ge=256)]
    confirm: ConfirmSettings


class UpdateSettings(_Strict):
    """How openagent recognises an out-of-date agent or ACP bridge."""

    outdated_patterns: tuple[str, ...]
    """Case-insensitive regular expressions matched against agent errors."""
    culprit_patterns: tuple[str, ...]
    """Expressions whose ``what`` group names the part that must be newer."""

    @field_validator("outdated_patterns", "culprit_patterns")
    @classmethod
    def _compiles(cls, patterns: tuple[str, ...]) -> tuple[str, ...]:
        for pattern in patterns:
            try:
                re.compile(pattern)
            except re.error as error:
                raise ValueError(f"invalid pattern {pattern!r}: {error}") from error
        return patterns


class ChatSettings(_Strict):
    """The interactive chat (``openagent`` with no command)."""

    mode: Literal["plan", "manual", "auto"]
    agent: str
    """Agent to open; empty means the first agent you added."""
    max_log_lines: Annotated[int, Field(ge=100)]
    """Lines kept on screen; the full transcript is in the run folder."""


class Settings(_Strict):
    """All settings."""

    chat: ChatSettings
    harness: HarnessSettings
    exec: ExecSettings
    run: RunSettings
    processes: ProcessSettings
    storage: StorageSettings
    watch: WatchSettings
    acp_permissions: AcpPermissionSettings
    updates: UpdateSettings
    agents: dict[str, AgentSettings] = Field(default_factory=dict)


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Return ``base`` with ``override`` applied; nested tables merge, other values replace."""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def read_toml(text: str, source: str) -> dict[str, Any]:
    """Parse TOML text, naming ``source`` in errors.

    Raises
    ------
    UserError
        If the text is not valid TOML.
    """
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise UserError(f"{source}: invalid TOML: {error}") from error


def validation_issues(error: ValidationError) -> list[tuple[tuple[str | int, ...], str]]:
    """Each pydantic problem as its key path and one line naming the exact key."""
    return [
        (
            tuple(issue["loc"]),
            f"{'.'.join(str(p) for p in issue['loc']) or '(root)'}: {issue['msg']}",
        )
        for issue in error.errors()
    ]


def format_validation_error(source: str, what: str, error: ValidationError) -> str:
    """Render a pydantic error as one line per problem, naming the exact key."""
    problems = "\n".join(f"  {line}" for _, line in validation_issues(error))
    return f"{source}: invalid {what}:\n{problems}"


def parse_settings(text: str, source: str) -> Settings:
    """Parse user settings text on top of the shipped defaults.

    Raises
    ------
    UserError
        If the text is not valid TOML or does not match the schema.
    """
    defaults = read_toml(DEFAULTS_FILE.read_text(encoding="utf-8"), str(DEFAULTS_FILE))
    merged = deep_merge(defaults, read_toml(text, source))
    try:
        return Settings.model_validate(merged)
    except ValidationError as error:
        raise UserError(format_validation_error(source, "settings", error)) from error


def load_settings(path: Path) -> Settings:
    """Load settings from ``path``; a missing file means the shipped defaults."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    except OSError as error:
        raise UserError(f"cannot read {path}: {error}") from error
    return parse_settings(text, str(path))
