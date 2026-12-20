"""Add and remove agents: the user decides which agents exist.

- openagent starts the given command, asks the agent about itself over ACP, and
  writes the profile from the answers.
- Or the user imports a profile file, e.g. one written on another machine.
"""

from __future__ import annotations

import re
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from src.adapters.acp_probe import (
    PROTOCOL_VERSION,
    AcpInfo,
    AcpProbeError,
    AcpVersionError,
    acp_handshake,
)
from src.adapters.base import PermissionLevel
from src.adapters.outdated import AgentRef, UpdateAdvice, protocol_problem
from src.adapters.profile import AGENT_ID_PATTERN, Profile, parse_profile_text
from src.adapters.profile_builder import build_acp_profile, profile_toml
from src.config.settings import AcpPermissionSettings, read_toml
from src.discovery.executables import find_executable
from src.utils.errors import UserError

_AGENT_ID = re.compile(AGENT_ID_PATTERN)


def profile_path(profiles_dir: Path, agent_id: str, *, force: bool) -> Path:
    """Return where an agent's profile goes, refusing bad names and accidental overwrites.

    Raises
    ------
    UserError
        If the name is invalid or the agent exists and ``force`` is false.
    """
    if not _AGENT_ID.fullmatch(agent_id):
        raise UserError(
            f'invalid agent name "{agent_id}" (lowercase letters, digits, _ and -, '
            "starting with a letter)"
        )
    path = profiles_dir / f"{agent_id}.toml"
    if path.exists() and not force:
        raise UserError(f'agent "{agent_id}" already exists ({path}); use --force to replace it')
    return path


async def probe_acp_command(
    command: list[str],
    env: Mapping[str, str],
    scratch_root: Path,
    timeout: float,
    grace: float,
    advice: UpdateAdvice | None = None,
    agent_id: str = "NAME",
) -> AcpInfo:
    """Start ``command`` as an ACP server and learn about the agent.

    A throwaway folder is used as the session's working directory.

    Raises
    ------
    UserError
        If the binary is missing or does not speak ACP.
    """
    if not command:
        raise UserError("give the command that starts the agent's ACP server after --")
    binary_path = find_executable(command[0], env.get("PATH"))
    if binary_path is None:
        raise UserError(f'"{command[0]}" was not found on PATH')
    scratch_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=scratch_root) as scratch:
        try:
            return await acp_handshake(
                binary_path,
                command[1:],
                env=env,
                cwd=Path(scratch),
                timeout=timeout,
                grace=grace,
                open_session=True,
            )
        except AcpVersionError as error:
            agent = AgentRef(agent_id, command)
            problem = protocol_problem(error.reported, PROTOCOL_VERSION, agent)
            raise UserError(f"{' '.join(command)}: {problem or error}") from error
        except AcpProbeError as error:
            text = f"{' '.join(command)}: {error}"
            agent = AgentRef(agent_id, command)
            raise UserError(advice.annotate(text, agent) if advice else text) from error


def write_acp_profile(
    path: Path,
    agent_id: str,
    command: list[str],
    info: AcpInfo,
    modes: Mapping[PermissionLevel, str | None],
    allow: AcpPermissionSettings,
) -> Profile:
    """Write the profile for an ACP agent and return it (validated before writing)."""
    data = build_acp_profile(
        agent_id,
        command,
        info,
        modes,
        {level: getattr(allow, level.value) for level in PermissionLevel},
    )
    header = [
        f"{info.name or agent_id}, added with:",
        f"  openagent agents add {agent_id} -- {' '.join(command)}",
        f"Written {datetime.now(UTC):%Y-%m-%d} from what the agent reported over ACP.",
        "Edit freely; `openagent agents add --force` writes it again.",
    ]
    text = profile_toml(data, header)
    profile = parse_profile_text(agent_id, text, str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return profile


def import_profile(path: Path, agent_id: str, source: Path) -> Profile:
    """Copy a profile file into place after validating it.

    Raises
    ------
    UserError
        If the file cannot be read, is invalid, or names another agent.
    """
    try:
        text = source.read_text(encoding="utf-8")
    except OSError as error:
        raise UserError(f"cannot read {source}: {error}") from error
    declared = read_toml(text, str(source)).get("id")
    if declared is not None and declared != agent_id:
        raise UserError(f'{source} is the profile of "{declared}", not "{agent_id}"')
    profile = parse_profile_text(agent_id, text, str(source))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return profile


def remove_profile(profiles_dir: Path, agent_id: str) -> Path:
    """Delete an agent's profile file.

    Raises
    ------
    UserError
        If there is no such agent.
    """
    path = profiles_dir / f"{agent_id}.toml"
    if not _AGENT_ID.fullmatch(agent_id) or not path.is_file():
        raise UserError(f'no agent "{agent_id}" (nothing at {path})')
    path.unlink()
    return path
