"""Write an agent profile from what an ACP agent reports about itself."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

import tomli_w

from src.adapters.acp_probe import PROTOCOL_VERSION, AcpInfo
from src.adapters.base import EFFORT_PATTERN, MODEL_ID_PATTERN, PermissionLevel

MODEL_CATEGORY = "model"
MODE_CATEGORY = "mode"
EFFORT_CATEGORY = "thought_level"
"""ACP's standard session config option categories."""

_MODEL_ID = re.compile(MODEL_ID_PATTERN)
_EFFORT = re.compile(EFFORT_PATTERN)


def build_acp_profile(
    agent_id: str,
    command: list[str],
    info: AcpInfo,
    modes: Mapping[PermissionLevel, str | None],
    allow_kinds: Mapping[PermissionLevel, tuple[str, ...]],
) -> dict[str, Any]:
    """Return profile data (ready for TOML) for an ACP agent.

    Parameters
    ----------
    command
        The command that starts the agent's ACP server: binary, then arguments.
    info
        What the agent reported (see :func:`acp_handshake`).
    modes
        The agent's session mode to use for each permission level, if any.
    allow_kinds
        Tool kinds approved at each level when the agent asks.
    """
    model = info.option(MODEL_CATEGORY)
    effort = info.option(EFFORT_CATEGORY)
    mode = info.option(MODE_CATEGORY)
    acp: dict[str, Any] = {"protocol_version": PROTOCOL_VERSION, "model_via": "config_option"}
    if effort is not None:
        acp["effort_category"] = EFFORT_CATEGORY
    if mode is not None:
        acp["mode_category"] = MODE_CATEGORY
    permissions: dict[str, Any] = {}
    for level in PermissionLevel:
        spec: dict[str, Any] = {"allow_kinds": list(allow_kinds[level])}
        if modes.get(level):
            spec["mode"] = modes[level]
        permissions[level.value] = spec
    data: dict[str, Any] = {
        "display_name": info.name or agent_id,
        "binary": command[0],
        "login_hint": info.auth_hints[0] if info.auth_hints else f"see the {command[0]} docs",
    }
    if info.version:
        data["verified_version"] = info.version
    if effort is not None:
        data["efforts"] = [c.value for c in effort.choices if _EFFORT.fullmatch(c.value)]
    if model is not None:
        data["models"] = [
            {"id": c.value, **({"description": c.name} if c.name else {})}
            for c in model.choices
            if _MODEL_ID.fullmatch(c.value)
        ]
    data["command"] = {"base": command[1:]}
    data["acp"] = acp
    data["permissions"] = permissions
    return data


def profile_toml(data: Mapping[str, Any], header: list[str]) -> str:
    """Render profile data as TOML, with ``#`` comment lines on top."""
    comments = "".join(f"# {line}\n" if line else "#\n" for line in header)
    return f"{comments}\n{tomli_w.dumps(dict(data))}"
