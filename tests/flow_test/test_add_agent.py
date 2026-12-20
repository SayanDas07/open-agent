"""Adding an agent: ACP handshake, generated profile, first prompt, CLI."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from src.adapters.acp_adapter import AcpAdapter
from src.adapters.acp_probe import acp_handshake
from src.adapters.base import DoneEvent, PermissionLevel, SessionOptions
from src.adapters.profile import load_profiles
from src.cli import app
from src.cli.context import AppContext, build_context
from src.config.settings import parse_settings
from src.discovery.registration import (
    profile_path,
    write_acp_profile,
)
from tests.acp_helpers import FakeServer
from tests.conftest import FAKE_ACP_PROFILE

runner = CliRunner()


SETTINGS = parse_settings("", "test")


OPTIONS = [
    {
        "id": "model",
        "category": "model",
        "options": [{"value": "m1", "name": "Model One"}, {"value": "m2"}],
    },
    {
        "id": "mode",
        "category": "mode",
        "options": [{"value": "ask"}, {"value": "plan"}, {"value": "build"}],
    },
    {"id": "effort", "category": "thought_level", "options": [{"value": "low"}, {"value": "high"}]},
]


SPEC: dict[str, Any] = {
    "options": OPTIONS,
    "info": {"name": "Fake Agent", "version": "3.2.1"},
    "auth": [{"id": "x", "name": "Login", "description": "Run `fake login`"}],
    "load": True,
}


@pytest.fixture
def server(tmp_path: Path) -> FakeServer:
    fake = FakeServer(tmp_path / "acp")
    fake.configure(**SPEC)
    return fake


async def handshake(server: FakeServer, tmp_path: Path, *, session: bool = True) -> Any:
    return await acp_handshake(
        str(server.root / "bin" / "acpfake"),
        ["acp"],
        env=server.env,
        cwd=tmp_path,
        timeout=10,
        grace=1,
        open_session=session,
    )


async def test_handshake_reads_everything_from_the_agent(
    server: FakeServer, tmp_path: Path
) -> None:
    info = await handshake(server, tmp_path)
    assert (info.name, info.version, info.load_session) == ("Fake Agent", "3.2.1", True)
    assert info.auth_hints == ("Run `fake login`",)
    model = info.option("model")
    assert model is not None and [c.value for c in model.choices] == ["m1", "m2"]
    assert info.option("thought_level") is not None


async def test_handshake_without_session_skips_session_new(
    server: FakeServer, tmp_path: Path
) -> None:
    info = await handshake(server, tmp_path, session=False)
    assert info.version == "3.2.1" and info.options == ()
    assert "session/new" not in server.methods()


async def test_generated_profile_is_valid_and_drives_the_agent(
    server: FakeServer, tmp_path: Path
) -> None:
    info = await handshake(server, tmp_path)
    folder = tmp_path / "agents"
    modes = {
        PermissionLevel.READ: "plan",
        PermissionLevel.EDIT: "build",
        PermissionLevel.FULL: None,
    }
    profile = write_acp_profile(
        profile_path(folder, "fake", force=False),
        "fake",
        [str(server.root / "bin" / "acpfake"), "acp"],
        info,
        modes,
        SETTINGS.acp_permissions,
    )
    assert profile.display_name == "Fake Agent" and profile.verified_version == "3.2.1"
    assert profile.efforts == ("low", "high") and [m.id for m in profile.models] == ["m1", "m2"]
    assert profile.permissions[PermissionLevel.READ].mode == "plan"
    assert profile.permissions[PermissionLevel.FULL].allows("anything")
    assert not profile.permissions[PermissionLevel.READ].allows("execute")
    text = (folder / "fake.toml").read_text()
    assert text.startswith("# Fake Agent, added with:")
    assert load_profiles(folder)["fake"] == profile

    adapter = AcpAdapter(profile, binary=None, env=server.env, probe_timeout=10, kill_grace=1)
    detected = await adapter.detect()
    assert detected is not None
    assert detected.version == "3.2.1" and detected.efforts == ("low", "high")
    session = await adapter.start_session(
        SessionOptions(tmp_path, PermissionLevel.READ, "m2", "high")
    )
    async with contextlib.aclosing(adapter.prompt(session, "hi")) as events:
        assert isinstance([e async for e in events][-1], DoneEvent)
    configured = [
        m["params"] for m in server.received() if m.get("method") == "session/set_config_option"
    ]
    assert {"configId": "mode", "value": "plan"} in [
        {k: v for k, v in c.items() if k != "sessionId"} for c in configured
    ]
    assert {"configId": "effort", "value": "high"} in [
        {k: v for k, v in c.items() if k != "sessionId"} for c in configured
    ]


async def test_adapter_uses_set_model_and_set_mode_for_older_agents(
    server: FakeServer, tmp_path: Path
) -> None:
    server.configure(
        legacy={
            "models": {"availableModels": [{"modelId": "old-m"}]},
            "modes": {"availableModes": [{"id": "careful"}]},
        }
    )
    info = await handshake(server, tmp_path)
    modes = {
        PermissionLevel.READ: "careful",
        PermissionLevel.EDIT: None,
        PermissionLevel.FULL: None,
    }
    profile = write_acp_profile(
        tmp_path / "agents" / "old.toml",
        "old",
        [str(server.root / "bin" / "acpfake"), "acp"],
        info,
        modes,
        SETTINGS.acp_permissions,
    )
    adapter = AcpAdapter(profile, binary=None, env=server.env, probe_timeout=10, kill_grace=1)
    session = await adapter.start_session(SessionOptions(tmp_path, PermissionLevel.READ, "old-m"))
    async with contextlib.aclosing(adapter.prompt(session, "hi")) as events:
        _ = [e async for e in events]
    assert {"session/set_model", "session/set_mode"} <= set(server.methods())


# --- CLI ------------------------------------------------------------------------


@pytest.fixture
def cli_env(tmp_path: Path, server: FakeServer, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    env = {
        "OPENAGENT_CONFIG_DIR": str(tmp_path / "config"),
        "OPENAGENT_DATA_DIR": str(tmp_path / "data"),
        "PATH": server.env["PATH"],
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return env


def fresh(env: dict[str, str]) -> AppContext:
    return build_context(env)


def test_cli_add_list_and_remove(cli_env: dict[str, str]) -> None:
    empty = fresh(cli_env)
    try:
        listed = runner.invoke(app, ["agents"], obj=empty)
    finally:
        empty.close()
    assert "No agents yet" in listed.output

    ctx = fresh(cli_env)
    try:
        added = runner.invoke(
            app, ["agents", "add", "fake", "--read-mode", "plan", "--", "acpfake", "acp"], obj=ctx
        )
    finally:
        ctx.close()
    assert added.exit_code == 0, added.output
    assert "added Fake Agent 3.2.1 as 'fake'" in added.output
    assert "read=plan" in added.output

    ctx = fresh(cli_env)
    try:
        table = runner.invoke(app, ["agents", "--json"], obj=ctx)
        again = runner.invoke(app, ["agents", "add", "fake", "--", "acpfake", "acp"], obj=ctx)
        removed = runner.invoke(app, ["agents", "remove", "fake", "--yes"], obj=ctx)
    finally:
        ctx.close()
    (agent,) = json.loads(table.output)
    assert agent["id"] == "fake" and agent["version"] == "3.2.1" and agent["ready"]
    assert again.exit_code == 2 and "already exists" in again.output
    assert removed.exit_code == 0 and "removed fake" in removed.output


def test_cli_add_needs_exactly_one_source(cli_env: dict[str, str]) -> None:
    ctx = fresh(cli_env)
    try:
        neither = runner.invoke(app, ["agents", "add", "x"], obj=ctx)
        bad_mode = runner.invoke(
            app, ["agents", "add", "x", "--read-mode", "nope", "--", "acpfake", "acp"], obj=ctx
        )
        profile_file = Path(cli_env["OPENAGENT_DATA_DIR"]).parent / "beta-profile.toml"
        profile_file.write_text(FAKE_ACP_PROFILE)
        from_file = runner.invoke(
            app, ["agents", "add", "beta", "--file", str(profile_file)], obj=ctx
        )
    finally:
        ctx.close()
    assert neither.exit_code == 2 and "either the ACP command" in neither.output
    assert bad_mode.exit_code == 2 and 'no mode "nope"' in bad_mode.output
    assert from_file.exit_code == 0 and "added Fake ACP as 'beta'" in from_file.output


def test_no_agents_means_an_empty_registry(tmp_path: Path) -> None:
    ctx = build_context(
        {"OPENAGENT_CONFIG_DIR": str(tmp_path / "c"), "OPENAGENT_DATA_DIR": str(tmp_path / "d")}
    )
    try:
        assert dict(ctx.registry) == {}
    finally:
        ctx.close()
