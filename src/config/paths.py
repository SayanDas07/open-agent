"""Where openagent keeps its files (XDG locations on Linux)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import platformdirs

APP_NAME = "openagent"

PACKAGE_DIR = Path(__file__).resolve().parent.parent
"""The installed ``src`` package, which ships the workflow library."""

SHIPPED_WORKFLOWS_DIR = PACKAGE_DIR / "workflows"


@dataclass(frozen=True, slots=True)
class Paths:
    """Resolved locations.

    Attributes
    ----------
    config_dir
        User configuration, ``~/.config/openagent`` by default.
    data_dir
        State, ``~/.local/share/openagent`` by default.
    """

    config_dir: Path
    data_dir: Path

    @property
    def config_file(self) -> Path:
        """User settings."""
        return self.config_dir / "config.toml"

    @property
    def profiles_dir(self) -> Path:
        """Agent profiles: one file per agent the user added."""
        return self.config_dir / "agents"

    @property
    def scratch_dir(self) -> Path:
        """Throwaway folders, e.g. for asking a new agent about itself."""
        return self.data_dir / "scratch"

    @property
    def workflows_dir(self) -> Path:
        """User workflows; they take precedence over the shipped library."""
        return self.config_dir / "workflows"

    @property
    def layouts_dir(self) -> Path:
        """Where the workflow maker keeps each workflow's node positions."""
        return self.data_dir / "layouts"

    @property
    def database(self) -> Path:
        """The SQLite state database."""
        return self.data_dir / "state.db"

    @property
    def runs_dir(self) -> Path:
        """Parent folder of every run folder."""
        return self.data_dir / "runs"

    @property
    def locks_dir(self) -> Path:
        """Lock files that serialize git operations per repository."""
        return self.data_dir / "locks"


def resolve_paths(env: Mapping[str, str] | None = None) -> Paths:
    """Resolve paths, honouring ``OPENAGENT_CONFIG_DIR`` and ``OPENAGENT_DATA_DIR`` overrides.

    Without overrides, the XDG base directories apply (``XDG_CONFIG_HOME``,
    ``XDG_DATA_HOME``), falling back to ``~/.config`` and ``~/.local/share``.
    """
    env = os.environ if env is None else env
    config_dir = env.get("OPENAGENT_CONFIG_DIR") or platformdirs.user_config_dir(APP_NAME)
    data_dir = env.get("OPENAGENT_DATA_DIR") or platformdirs.user_data_dir(APP_NAME)
    return Paths(
        config_dir=Path(config_dir).expanduser().resolve(),
        data_dir=Path(data_dir).expanduser().resolve(),
    )
