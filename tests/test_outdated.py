"""Telling the user that an agent, or its ACP bridge, needs updating."""

from __future__ import annotations

import contextlib
from pathlib import Path

import pytest

from src.adapters.acp_adapter import AcpAdapter
from src.adapters.base import ErrorEvent, PermissionLevel, SessionOptions
from src.adapters.outdated import AgentRef, UpdateAdvice, protocol_problem
from src.adapters.profile import Profile
from src.config.settings import parse_settings
from src.discovery.registration import probe_acp_command
from src.utils.errors import UserError
from tests.test_acp_adapter import FakeServer

UPDATES = parse_settings("", "test").updates
ADVICE = UpdateAdvice.from_settings(UPDATES.outdated_patterns, UPDATES.culprit_patterns)
COMMAND = ("acpfake", "acp")
AGENT = AgentRef("my-agent", COMMAND, "Some Agent", "1.2.0")


@pytest.mark.parametrize(
    "text",
    [
        "Internal error: this bridge requires a newer version of the CLI",
        "Please upgrade your client",
        "client is out of date",
        "Unsupported protocol version",
        "minimum required version is 2.0",
        "needs version 1.4 or later",
    ],
)
def test_version_errors_get_update_steps(text: str) -> None:
    advice = ADVICE.for_error(text, AGENT)
    assert advice is not None
    assert "Some Agent 1.2.0 (added as 'my-agent')" in advice
    assert "openagent agents add my-agent --force -- acpfake acp" in advice
    assert "@latest" in advice


@pytest.mark.parametrize(
    "text", ["model m3 not found", "rate limit exceeded", "failed to update the file"]
)
def test_other_errors_are_left_alone(text: str) -> None:
    assert ADVICE.annotate(text, AGENT) == text


@pytest.mark.parametrize(
    ("text", "culprit"),
    [
        ("This version requires a newer version of Foo.", "Foo"),
        ("needs a later version of the Foo CLI to continue", "Foo CLI"),
        ("please update foo-cli to the latest release", "foo-cli"),
        ("client is out of date", None),
    ],
)
def test_the_part_to_update_is_named(text: str, culprit: str | None) -> None:
    assert ADVICE.culprit(text) == culprit
    advice = ADVICE.for_error(text, AGENT)
    assert advice is not None
    assert (f"update {culprit} to its latest release" in advice) is (culprit is not None)


def test_agent_labels() -> None:
    assert AgentRef("a", COMMAND).label == "a"
    assert AgentRef("a", COMMAND, "a", "2").label == "a 2"
    assert AgentRef("a", COMMAND, "Agent A").label == "Agent A (added as 'a')"


def test_protocol_versions() -> None:
    agent = AgentRef("a", COMMAND)
    assert protocol_problem(1, 1, agent) is None
    assert protocol_problem(None, 1, agent) is None
    older = protocol_problem(1, 2, agent)
    assert older is not None and "a is out of date" in older
    assert "openagent needs version 2" in older and "agents add a --force" in older
    newer = protocol_problem(3, 1, agent)
    assert newer is not None and "openagent is out of date" in newer


async def _error(profile: Profile, server: FakeServer, tmp_path: Path) -> str:
    adapter = AcpAdapter(
        profile, binary=None, env=server.env, probe_timeout=5, kill_grace=1, advice=ADVICE
    )
    session = await adapter.start_session(SessionOptions(tmp_path, PermissionLevel.READ))
    async with contextlib.aclosing(adapter.prompt(session, "hi")) as events:
        found = [e async for e in events if isinstance(e, ErrorEvent)]
    assert found
    return found[-1].message


async def test_agent_error_explains_the_update(
    profiles: dict[str, Profile], tmp_path: Path
) -> None:
    server = FakeServer(tmp_path / "acp")
    server.configure(new_error="This version requires a newer version of the CLI")
    message = await _error(profiles["acpfake"], server, tmp_path)
    assert "requires a newer version" in message
    assert "Version problem with Fake ACP (added as 'acpfake')" in message
    assert "update CLI to its latest release" in message
    assert "openagent agents add acpfake --force" in message


async def test_older_protocol_explains_the_update(
    profiles: dict[str, Profile], tmp_path: Path
) -> None:
    server = FakeServer(tmp_path / "acp")
    server.configure(protocol=0)
    message = await _error(profiles["acpfake"], server, tmp_path)
    assert "speaks ACP version 0, openagent needs version 1" in message


async def test_adding_an_outdated_agent_explains_the_update(tmp_path: Path) -> None:
    server = FakeServer(tmp_path / "acp")
    server.configure(new_error="please upgrade to the latest release")
    command = [str(server.root / "bin" / "acpfake")]
    with pytest.raises(UserError, match="agents add mine --force"):
        await probe_acp_command(command, server.env, tmp_path, 10, 1, ADVICE, "mine")
    server.configure(protocol=0)
    with pytest.raises(UserError, match="openagent needs version 1"):
        await probe_acp_command(command, server.env, tmp_path, 10, 1, ADVICE, "mine")
