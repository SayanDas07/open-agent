"""Shared fixtures."""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from src.adapters.base import AdapterRegistry
from src.adapters.profile import Profile, parse_profile_text
from src.config.settings import Settings, parse_settings
from src.discovery.service import DiscoveryService
from src.harness.exec_service import ExecService
from src.store.store import Store
from src.workspace.manager import Workspace
from tests.acp_helpers import FakeServer
from tests.engine_helpers import Env
from tests.fakes import FakeAdapter

FAKE_ACP_PROFILE = """
display_name = "Fake ACP"
binary = "acpfake"
login_hint = "acpfake auth login"

[command]
base = ["acp"]

[acp]
protocol_version = 1
mode_category = "mode"
effort_category = "thought_level"

[permissions.read]
mode = "plan"
allow_kinds = ["read", "search", "think"]

[permissions.edit]
mode = "build"
allow_kinds = ["read", "search", "think", "edit", "delete", "move"]

[permissions.full]
mode = "build"
allow_kinds = ["*"]
"""
"""A profile like the one `openagent agents add` writes, for the fake ACP server."""


@pytest.fixture
def profiles() -> dict[str, Profile]:
    return {"acpfake": parse_profile_text("acpfake", FAKE_ACP_PROFILE, "test")}


@pytest.fixture
def settings() -> Settings:
    return parse_settings("", "test")


@pytest.fixture
def store(tmp_path: Path, settings: Settings) -> Iterator[Store]:
    db = Store.open(tmp_path / "data" / "state.db", settings.storage.busy_timeout)
    yield db
    db.close()


@pytest.fixture
def fake_adapter() -> FakeAdapter:
    return FakeAdapter("alpha")


@pytest.fixture
def registry(fake_adapter: FakeAdapter) -> AdapterRegistry:
    return {fake_adapter.id: fake_adapter}


@pytest.fixture
def discovery(registry: AdapterRegistry, store: Store, settings: Settings) -> DiscoveryService:
    return DiscoveryService(registry, store, settings)


@pytest.fixture
def exec_service(
    registry: AdapterRegistry, discovery: DiscoveryService, store: Store, tmp_path: Path
) -> ExecService:
    return ExecService(registry, discovery, store, tmp_path / "data" / "runs")


def git(cwd: Path, *args: str) -> str:
    """Run git in a test repository and return stdout."""
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A git repository with one commit on ``main``."""
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.com")
    (path / "README.md").write_text("hello\n")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "init")
    return path


@pytest.fixture
def server(tmp_path: Path) -> FakeServer:
    return FakeServer(tmp_path / "acp")


@pytest.fixture
def env(tmp_path: Path, store: Store, settings: Settings, repo: Path) -> Env:
    return Env(tmp_path, store, settings, repo)


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    return Workspace(tmp_path / "locks", 10.0, "openagent", "openagent@localhost")
