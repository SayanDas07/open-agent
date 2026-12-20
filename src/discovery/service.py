"""Detect installed agents, cache the results, and apply user config on top."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass

from src.adapters.base import (
    AdapterRegistry,
    AgentAdapter,
    AgentCapabilities,
    AuthLoggedOut,
    AuthUnknown,
    ModelInfo,
    Source,
    supported_efforts,
)
from src.config.settings import AgentSettings, Settings
from src.store.agents import CachedAgent, CachedAuth, NotInstalled
from src.store.store import Store
from src.utils.clock import utc_now


@dataclass(frozen=True, slots=True)
class AgentStatus:
    """An agent as the rest of openagent sees it: detection results plus config.

    Attributes
    ----------
    efforts
        Agent-level effort levels, in the agent's own names.
    efforts_source
        ``live`` (read from the agent), ``profile`` (from its profile),
        ``config`` (user override), or ``None`` when not installed.
    verified_version
        The agent version its profile was checked against, if any.
    """

    id: str
    display_name: str
    login_hint: str
    verified_version: str | None
    binary_path: str | None
    version: str | None
    auth: CachedAuth
    capabilities: AgentCapabilities | None
    models: tuple[ModelInfo, ...]
    efforts: tuple[str, ...]
    efforts_source: Source | None
    checked_at: str

    @property
    def installed(self) -> bool:
        """Whether the agent's binary was found."""
        return self.binary_path is not None

    @property
    def ready(self) -> bool:
        """Installed and not known to be logged out (some agents have no login check)."""
        return self.installed and not isinstance(self.auth, AuthLoggedOut)

    def find_model(self, model_id: str) -> ModelInfo | None:
        """Return the model with this id, if the agent offers it."""
        return next((m for m in self.models if m.id == model_id), None)

    def accepts_model(self, model_id: str) -> bool:
        """Whether ``model_id`` may be used.

        An agent whose models are unknown (it cannot list them and none are
        configured) accepts any name and rejects bad ones itself.
        """
        return not self.models or self.find_model(model_id) is not None

    def efforts_for(self, model_id: str | None) -> tuple[str, ...]:
        """Return the effort levels valid for a model (or for the agent's default model)."""
        model = self.find_model(model_id) if model_id else None
        return supported_efforts(self.efforts, model)


def merge_models(
    detected: tuple[ModelInfo, ...], configured: AgentSettings | None
) -> tuple[ModelInfo, ...]:
    """Overlay config models on detected ones: same id replaces, new ids are appended."""
    if configured is None or not configured.models:
        return detected
    merged = {model.id: model for model in detected}
    for entry in configured.models:
        merged[entry.id] = ModelInfo(
            id=entry.id, efforts=entry.efforts, source="config", description=entry.description
        )
    return tuple(merged.values())


class DiscoveryService:
    """Answers "which agents are installed, and what can they do?" for every profile.

    Detection results are cached in the database and only refreshed on
    request (or when an agent has never been detected), because probing runs
    each agent's CLI several times.
    """

    def __init__(
        self,
        registry: AdapterRegistry,
        store: Store,
        settings: Settings,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self._registry = registry
        self._store = store
        self._settings = settings
        self._clock = clock

    async def list(self, *, refresh: bool = False) -> list[AgentStatus]:
        """Return every known agent, detecting the ones not cached yet."""
        cached = {agent.id: agent for agent in self._store.agents.list()}
        stale = [a for a in self._registry.values() if refresh or a.id not in cached]
        for agent in await asyncio.gather(*(self._detect(a) for a in stale)):
            self._store.agents.upsert(agent)
            cached[agent.id] = agent
        return [
            self._view(adapter, cached[agent_id]) for agent_id, adapter in self._registry.items()
        ]

    async def get(self, agent_id: str, *, refresh: bool = False) -> AgentStatus | None:
        """Return one agent, or ``None`` if openagent has no adapter for it."""
        adapter = self._registry.get(agent_id)
        if adapter is None:
            return None
        cached = None if refresh else self._store.agents.get(agent_id)
        if cached is None:
            cached = await self._detect(adapter)
            self._store.agents.upsert(cached)
        return self._view(adapter, cached)

    async def _detect(self, adapter: AgentAdapter) -> CachedAgent:
        checked_at = self._clock()
        try:
            info = await adapter.detect()
        except Exception as error:
            return CachedAgent(
                id=adapter.id,
                binary_path=None,
                version=None,
                auth=AuthUnknown(f"detection failed: {error}"),
                capabilities=None,
                models=(),
                efforts=(),
                efforts_source=None,
                checked_at=checked_at,
            )
        if info is None:
            return CachedAgent(
                id=adapter.id,
                binary_path=None,
                version=None,
                auth=NotInstalled(),
                capabilities=None,
                models=(),
                efforts=(),
                efforts_source=None,
                checked_at=checked_at,
            )
        return CachedAgent(
            id=info.id,
            binary_path=info.binary_path,
            version=info.version,
            auth=info.auth,
            capabilities=info.capabilities,
            models=info.models,
            efforts=info.efforts,
            efforts_source=info.efforts_source,
            checked_at=checked_at,
        )

    def _view(self, adapter: AgentAdapter, cached: CachedAgent) -> AgentStatus:
        configured = self._settings.agents.get(adapter.id)
        efforts, efforts_source = cached.efforts, cached.efforts_source
        if cached.installed and configured and configured.efforts:
            efforts, efforts_source = configured.efforts, "config"
        return AgentStatus(
            id=adapter.id,
            display_name=adapter.display_name,
            login_hint=adapter.login_hint,
            verified_version=adapter.verified_version,
            binary_path=cached.binary_path,
            version=cached.version,
            auth=cached.auth,
            capabilities=cached.capabilities,
            models=merge_models(cached.models, configured) if cached.installed else (),
            efforts=efforts,
            efforts_source=efforts_source,
            checked_at=cached.checked_at,
        )
