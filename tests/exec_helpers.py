"""Helpers for tests that run single prompts."""

from __future__ import annotations

from pathlib import Path

from src.adapters.base import (
    AgentAdapter,
    PermissionLevel,
)
from src.config.settings import parse_settings
from src.discovery.service import DiscoveryService
from src.harness.exec_service import ExecRequest, ExecService
from src.store.store import Store
from tests.fakes import FakeAdapter

DEFAULTS = parse_settings("", "test")


def request(tmp_path: Path, **overrides: object) -> ExecRequest:
    base: dict[str, object] = {
        "agent": "alpha",
        "prompt": "hello",
        "cwd": tmp_path,
        "permissions": PermissionLevel.READ,
        "timeout": 30.0,
        "session_name": "main",
    }
    base.update(overrides)
    return ExecRequest(**base)  # type: ignore[arg-type]


def service_for(adapter: FakeAdapter, store: Store, tmp_path: Path) -> ExecService:
    registry = {adapter.id: adapter}
    return ExecService(
        registry, DiscoveryService(registry, store, DEFAULTS), store, tmp_path / "runs"
    )


def service(adapter: AgentAdapter, store: Store, root: Path, config: str) -> ExecService:
    settings = parse_settings("[harness]\n" + config, "test")
    registry = {adapter.id: adapter}
    return ExecService(
        registry,
        DiscoveryService(registry, store, settings),
        store,
        root / "runs",
        harness=settings.harness,
    )
