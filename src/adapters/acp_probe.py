"""Ask an ACP agent about itself: name, version, login methods, models, modes, efforts.

Used to detect ACP agents and to write a profile for a new one automatically
(``openagent agents add NAME -- COMMAND``). Everything comes from the agent; the
only input is the command that starts its ACP server.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.adapters.jsonrpc import AcpError, ConnectionLostError, JsonRpcConnection
from src.adapters.process import terminate_tree

PROTOCOL_VERSION = 1
"""The ACP version openagent speaks (the protocol's own version number)."""


class AcpProbeError(Exception):
    """The command did not behave like an ACP agent."""


class AcpVersionError(AcpProbeError):
    """The agent speaks a different ACP protocol version."""

    def __init__(self, reported: int) -> None:
        super().__init__(f"speaks ACP version {reported}, openagent speaks {PROTOCOL_VERSION}")
        self.reported = reported


@dataclass(frozen=True, slots=True)
class AcpChoice:
    """One value of a session setting."""

    value: str
    name: str | None


@dataclass(frozen=True, slots=True)
class AcpOption:
    """A session setting the agent offers (model, mode, effort, ...).

    Attributes
    ----------
    legacy
        ``set_model`` / ``set_mode`` for agents that use the older ACP fields
        instead of ``configOptions``; ``None`` for config options.
    """

    id: str
    category: str | None
    choices: tuple[AcpChoice, ...]
    legacy: str | None = None


@dataclass(frozen=True, slots=True)
class AcpInfo:
    """What an ACP agent said about itself."""

    name: str | None
    version: str | None
    load_session: bool
    auth_hints: tuple[str, ...]
    options: tuple[AcpOption, ...]

    def option(self, category: str) -> AcpOption | None:
        """Return the setting of this category, if offered."""
        return next((o for o in self.options if o.category == category), None)


def _choices(raw: Any, value_key: str) -> tuple[AcpChoice, ...]:
    if not isinstance(raw, list):
        return ()
    found = []
    for item in raw:
        if isinstance(item, dict) and isinstance(item.get(value_key), str):
            name = item.get("name")
            found.append(AcpChoice(item[value_key], name if isinstance(name, str) else None))
    return tuple(found)


def session_options(result: Any) -> tuple[AcpOption, ...]:
    """Read the settings from a ``session/new`` or ``session/load`` result.

    Both the current ``configOptions`` and the older ``models`` / ``modes``
    fields are understood.
    """
    if not isinstance(result, dict):
        return ()
    options: list[AcpOption] = []
    for raw in result.get("configOptions") or []:
        if isinstance(raw, dict) and isinstance(raw.get("id"), str):
            category = raw.get("category")
            options.append(
                AcpOption(
                    raw["id"],
                    category if isinstance(category, str) else None,
                    _choices(raw.get("options"), "value"),
                )
            )
    categories = {o.category for o in options}
    models = result.get("models")
    if "model" not in categories and isinstance(models, dict):
        choices = _choices(models.get("availableModels"), "modelId")
        options.append(AcpOption("model", "model", choices, "set_model"))
    modes = result.get("modes")
    if "mode" not in categories and isinstance(modes, dict):
        options.append(
            AcpOption("mode", "mode", _choices(modes.get("availableModes"), "id"), "set_mode")
        )
    return tuple(options)


async def _no_requests(_method: str, _params: dict[str, Any]) -> dict[str, Any] | None:
    return None


async def acp_handshake(
    binary_path: str,
    args: list[str],
    *,
    env: Mapping[str, str],
    cwd: Path,
    timeout: float,
    grace: float,
    open_session: bool,
) -> AcpInfo:
    """Start the agent's ACP server, ask about it, and stop it.

    ``open_session`` also creates a session in ``cwd`` to learn the models,
    modes and effort settings (agents only report those per session).

    Raises
    ------
    AcpProbeError
        If the command cannot start or does not answer like an ACP agent.
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            binary_path,
            *args,
            cwd=cwd,
            env=dict(env),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as error:
        raise AcpProbeError(f"cannot start {binary_path}: {error.strerror or error}") from error
    conn = JsonRpcConnection(proc, _no_requests, lambda _m, _p: None, None)
    try:
        async with asyncio.timeout(timeout):
            init = await conn.request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "clientCapabilities": {
                        "fs": {"readTextFile": False, "writeTextFile": False},
                        "terminal": False,
                    },
                },
            )
            reported = init.get("protocolVersion") if isinstance(init, dict) else None
            if (
                isinstance(reported, int)
                and not isinstance(reported, bool)
                and reported != PROTOCOL_VERSION
            ):
                raise AcpVersionError(reported)
            session = (
                await conn.request("session/new", {"cwd": str(cwd), "mcpServers": []})
                if open_session
                else None
            )
    except TimeoutError as error:
        raise AcpProbeError(f"no ACP answer within {timeout:g}s") from error
    except (AcpError, ConnectionLostError) as error:
        lines = conn.stderr_tail.strip().splitlines()[-1:]
        detail = str(error) if isinstance(error, AcpError) or not lines else lines[0]
        raise AcpProbeError(f"not an ACP agent, or it failed: {detail}") from error
    finally:
        if proc.stdin is not None and not proc.stdin.is_closing():
            proc.stdin.close()
        with contextlib.suppress(ProcessLookupError):
            await terminate_tree(proc, grace)
        await conn.close()
    if not isinstance(init, dict):
        raise AcpProbeError("the initialize answer is not an object")
    raw_info, raw_caps = init.get("agentInfo"), init.get("agentCapabilities")
    agent_info: dict[str, Any] = raw_info if isinstance(raw_info, dict) else {}
    caps: dict[str, Any] = raw_caps if isinstance(raw_caps, dict) else {}
    hints = tuple(
        str(m.get("description") or m.get("name"))
        for m in init.get("authMethods") or []
        if isinstance(m, dict) and (m.get("description") or m.get("name"))
    )
    name = agent_info.get("title") or agent_info.get("name")
    version = agent_info.get("version")
    return AcpInfo(
        name=name if isinstance(name, str) else None,
        version=version if isinstance(version, str) else None,
        load_session=bool(caps.get("loadSession")),
        auth_hints=hints,
        options=session_options(session),
    )
