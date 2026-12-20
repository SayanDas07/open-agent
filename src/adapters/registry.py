"""Build one ACP adapter per agent the user added."""

from __future__ import annotations

from collections.abc import Mapping

from src.adapters.acp_adapter import AcpAdapter
from src.adapters.base import AdapterRegistry, AgentAdapter
from src.adapters.outdated import UpdateAdvice
from src.adapters.profile import Profile
from src.config.settings import Settings
from src.utils.errors import UserError


def create_registry(
    profiles: Mapping[str, Profile], settings: Settings, env: Mapping[str, str]
) -> AdapterRegistry:
    """Create an adapter for every profile, applying per-agent settings.

    Raises
    ------
    UserError
        If settings mention an agent that has no profile.
    """
    unknown = sorted(set(settings.agents) - set(profiles))
    if unknown:
        raise UserError(
            f"config.toml: unknown agent(s) {', '.join(unknown)}; "
            f"known: {', '.join(sorted(profiles))}"
        )
    advice = UpdateAdvice.from_settings(
        settings.updates.outdated_patterns, settings.updates.culprit_patterns
    )
    adapters: dict[str, AgentAdapter] = {}
    for agent_id, profile in profiles.items():
        configured = settings.agents.get(agent_id)
        adapters[agent_id] = AcpAdapter(
            profile,
            binary=configured.binary if configured else None,
            env=env,
            probe_timeout=settings.processes.probe_timeout,
            kill_grace=settings.processes.kill_grace,
            advice=advice,
        )
    return adapters
