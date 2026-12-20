"""Agent profiles: one file per agent you added, describing how to drive it.

openagent speaks one protocol, the Agent Client Protocol (ACP), and ships no
agents. You add them: ``openagent agents add <id> -- <command>`` starts the
command, asks the agent about itself over ACP, and writes
``~/.config/openagent/agents/<id>.toml`` from the answers. The file can be edited.

A profile holds only what ACP cannot tell at run time: how to start the server,
which session mode each permission level uses, which tool kinds each level
approves, and a snapshot of the agent's models and effort levels.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from src.adapters.base import EFFORT_PATTERN, MODEL_ID_PATTERN, PermissionLevel
from src.config.settings import format_validation_error, read_toml
from src.utils.errors import UserError

AGENT_ID_PATTERN = r"^[a-z][a-z0-9_-]{0,31}$"

ArgList = tuple[str, ...]
PLACEHOLDERS = frozenset({"model"})
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CatalogModel(_Strict):
    """A model the agent reported when it was added."""

    id: Annotated[str, Field(pattern=MODEL_ID_PATTERN)]
    description: str | None = None
    efforts: tuple[Annotated[str, Field(pattern=EFFORT_PATTERN)], ...] | None = None


class Command(_Strict):
    """How to start the agent's ACP server.

    ``model`` is used only when ``acp.model_via = "args"``; ``{model}`` is
    substituted, and an argument whose value is missing is dropped.
    """

    base: ArgList = ()
    model: ArgList = ()


class AcpSpec(_Strict):
    """ACP settings.

    ``model_via``: the session setting whose category is ``model``
    (``config_option``), or the ``command.model`` arguments (``args``).
    ``effort_category`` and ``mode_category`` name the session settings used for
    effort levels and permission modes, when the agent offers them.
    """

    protocol_version: Annotated[int, Field(ge=1)]
    model_via: Literal["config_option", "args"] = "config_option"
    effort_category: str | None = None
    mode_category: str | None = None


class PermissionSpec(_Strict):
    """How one openagent permission level maps onto the agent.

    ``mode`` selects one of the agent's session modes; ``allow_kinds`` lists the
    tool kinds approved when the agent asks (``*`` approves everything, anything
    else is refused). ``args`` and ``env`` are added when the server starts.
    """

    args: ArgList = ()
    env: dict[str, str] = Field(default_factory=dict)
    mode: str | None = None
    allow_kinds: tuple[str, ...] = ()

    def allows(self, kind: str | None) -> bool:
        """Return whether a tool of this kind may run at this level."""
        return "*" in self.allow_kinds or (kind is not None and kind in self.allow_kinds)


class EnvSpec(_Strict):
    """Environment handling for the agent's processes."""

    drop: tuple[str, ...] = ()
    """Variables removed before starting the agent."""


class Profile(_Strict):
    """One agent you added."""

    id: Annotated[str, Field(pattern=AGENT_ID_PATTERN)]
    display_name: Annotated[str, Field(min_length=1)]
    binary: Annotated[str, Field(min_length=1)]
    login_hint: Annotated[str, Field(min_length=1)]
    verified_version: str | None = None
    """The agent version reported when the profile was written."""
    models: tuple[CatalogModel, ...] = ()
    efforts: tuple[Annotated[str, Field(pattern=EFFORT_PATTERN)], ...] = ()
    command: Command = Command()
    acp: AcpSpec
    permissions: dict[PermissionLevel, PermissionSpec]
    env: EnvSpec = EnvSpec()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        missing = [level.value for level in PermissionLevel if level not in self.permissions]
        if missing:
            raise ValueError(f"permissions missing for: {', '.join(missing)}")
        templates = [*self.command.base, *self.command.model]
        for spec in self.permissions.values():
            templates.extend(spec.args)
        unknown = {m for arg in templates for m in _PLACEHOLDER.findall(arg)} - PLACEHOLDERS
        if unknown:
            raise ValueError(f"unknown placeholders: {', '.join(sorted(unknown))}")
        return self


def render_args(templates: Iterable[str], values: Mapping[str, str | None]) -> list[str]:
    """Substitute placeholders; drop an argument whose placeholder has no value."""
    rendered: list[str] = []
    for template in templates:
        names = _PLACEHOLDER.findall(template)
        if any(values.get(name) is None for name in names):
            continue
        rendered.append(_PLACEHOLDER.sub(lambda match: str(values[match.group(1)]), template))
    return rendered


def _parse_profile(data: dict[str, Any], source: str) -> Profile:
    try:
        return Profile.model_validate(data)
    except ValidationError as error:
        raise UserError(format_validation_error(source, "agent profile", error)) from error


def _read_dir(directory: Path) -> dict[str, tuple[dict[str, Any], str]]:
    if not directory.is_dir():
        return {}
    found: dict[str, tuple[dict[str, Any], str]] = {}
    for path in sorted(directory.glob("*.toml")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as error:
            raise UserError(f"cannot read {path}: {error}") from error
        found[path.stem] = (read_toml(text, str(path)), str(path))
    return found


def load_profiles(directory: Path) -> dict[str, Profile]:
    """Load every agent profile in ``directory`` (one ``<id>.toml`` per agent).

    A missing folder means no agents yet. An ``id`` inside a file must match
    its file name.

    Raises
    ------
    UserError
        If a profile is not valid TOML or does not match the schema.
    """
    profiles: dict[str, Profile] = {}
    for agent_id, (raw, source) in sorted(_read_dir(directory).items()):
        data = {"id": agent_id, **raw}
        if data["id"] != agent_id:
            raise UserError(f"{source}: id {data['id']!r} does not match the file name")
        profiles[agent_id] = _parse_profile(data, source)
    return profiles


def parse_profile_text(agent_id: str, text: str, source: str) -> Profile:
    """Validate a profile given as TOML text, for the agent ``agent_id``.

    Raises
    ------
    UserError
        If the text is not valid TOML or does not match the schema.
    """
    data = read_toml(text, source)
    data = {"id": agent_id, **{k: v for k, v in data.items() if k != "id"}}
    return _parse_profile(data, source)
