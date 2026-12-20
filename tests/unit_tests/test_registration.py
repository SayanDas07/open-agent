"""Adding agents: probing errors, importing and removing profiles."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.adapters.acp_probe import AcpProbeError, acp_handshake
from src.adapters.profile import load_profiles
from src.discovery.registration import (
    import_profile,
    probe_acp_command,
    profile_path,
    remove_profile,
)
from src.utils.errors import UserError
from tests.conftest import FAKE_ACP_PROFILE


async def test_a_program_that_is_not_acp_is_refused(tmp_path: Path) -> None:
    with pytest.raises(AcpProbeError, match="not an ACP agent"):
        await acp_handshake(
            "/bin/cat", ["/dev/null"], env={}, cwd=tmp_path, timeout=5, grace=1, open_session=True
        )


async def test_probe_acp_command_errors(tmp_path: Path) -> None:
    with pytest.raises(UserError, match="not found on PATH"):
        await probe_acp_command(["no-such-agent-xyz"], {"PATH": "/usr/bin"}, tmp_path, 5, 1)
    with pytest.raises(UserError, match="after --"):
        await probe_acp_command([], {"PATH": "/usr/bin"}, tmp_path, 5, 1)


def test_import_validates_and_refuses_mismatched_ids(tmp_path: Path) -> None:
    folder = tmp_path / "agents"
    source = tmp_path / "mine.toml"
    source.write_text(FAKE_ACP_PROFILE)
    profile = import_profile(folder / "mine.toml", "mine", source)
    assert profile.display_name == "Fake ACP"
    bad = tmp_path / "x.toml"
    bad.write_text('id = "other"\n' + FAKE_ACP_PROFILE)
    with pytest.raises(UserError, match='profile of "other"'):
        import_profile(folder / "mine.toml", "mine", bad)
    broken = tmp_path / "broken.toml"
    broken.write_text("display_name = 1\n")
    with pytest.raises(UserError, match="invalid agent profile"):
        import_profile(folder / "broken.toml", "broken", broken)


def test_names_overwrites_and_removal(tmp_path: Path) -> None:
    folder = tmp_path / "agents"
    with pytest.raises(UserError, match="invalid agent name"):
        profile_path(folder, "Bad Name", force=False)
    source = tmp_path / "beta.toml"
    source.write_text(FAKE_ACP_PROFILE)
    import_profile(folder / "beta.toml", "beta", source)
    with pytest.raises(UserError, match="already exists"):
        profile_path(folder, "beta", force=False)
    assert profile_path(folder, "beta", force=True) == folder / "beta.toml"
    remove_profile(folder, "beta")
    assert load_profiles(folder) == {}
    with pytest.raises(UserError, match='no agent "beta"'):
        remove_profile(folder, "beta")
