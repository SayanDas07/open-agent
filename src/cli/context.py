"""Wiring: build the services a CLI invocation needs."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from src.adapters.base import AdapterRegistry
from src.adapters.profile import Profile, load_profiles
from src.adapters.registry import create_registry
from src.config.paths import Paths, resolve_paths
from src.config.settings import Settings, load_settings
from src.discovery.service import DiscoveryService
from src.engine.service import RunService
from src.harness.exec_service import ExecService
from src.store.store import Store
from src.workspace.manager import Workspace


@dataclass(slots=True)
class AppContext:
    """Everything a command can use. Built once per invocation."""

    paths: Paths
    settings: Settings
    profiles: dict[str, Profile]
    store: Store
    registry: AdapterRegistry
    discovery: DiscoveryService
    exec_service: ExecService
    run_service: RunService

    def close(self) -> None:
        """Release the database connection."""
        self.store.close()


def build_context(
    env: Mapping[str, str] | None = None, registry: AdapterRegistry | None = None
) -> AppContext:
    """Load settings and profiles, open the store and create services.

    Parameters
    ----------
    env
        Environment to read paths and PATH from; defaults to ``os.environ``.
    registry
        Adapters to use; defaults to one per agent profile. Tests pass fakes.
    """
    env = dict(os.environ if env is None else env)
    paths = resolve_paths(env)
    settings = load_settings(paths.config_file)
    profiles = load_profiles(paths.profiles_dir)
    # Everything that can fail on bad config comes before the database is opened.
    registry = registry if registry is not None else create_registry(profiles, settings, env)
    store = Store.open(paths.database, settings.storage.busy_timeout)
    discovery = DiscoveryService(registry, store, settings)
    workspace = Workspace(
        paths.locks_dir,
        settings.run.lock_timeout,
        settings.run.commit_name,
        settings.run.commit_email,
    )
    return AppContext(
        paths=paths,
        settings=settings,
        profiles=profiles,
        store=store,
        registry=registry,
        discovery=discovery,
        exec_service=ExecService(
            registry, discovery, store, paths.runs_dir, harness=settings.harness
        ),
        run_service=RunService(registry, discovery, store, paths, settings, workspace, env),
    )
