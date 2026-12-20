"""Agent profiles: schema, loading, placeholders."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.adapters.base import PermissionLevel
from src.adapters.profile import Profile, load_profiles, parse_profile_text, render_args
from src.utils.errors import UserError
from tests.conftest import FAKE_ACP_PROFILE


def test_the_fixture_profile_is_valid(profiles: dict[str, Profile]) -> None:
    profile = profiles["acpfake"]
    assert set(profile.permissions) == set(PermissionLevel)
    assert profile.permissions[PermissionLevel.READ].allows("read")
    assert not profile.permissions[PermissionLevel.READ].allows("execute")
    assert not profile.permissions[PermissionLevel.READ].allows(None)
    assert profile.permissions[PermissionLevel.FULL].allows("anything")


def test_no_agents_until_the_user_adds_them(tmp_path: Path) -> None:
    assert load_profiles(tmp_path / "missing") == {}
    (tmp_path / "thing.toml").write_text(FAKE_ACP_PROFILE)
    assert list(load_profiles(tmp_path)) == ["thing"]


def test_id_inside_a_file_must_match_its_name(tmp_path: Path) -> None:
    (tmp_path / "thing.toml").write_text('id = "other"\n' + FAKE_ACP_PROFILE)
    with pytest.raises(UserError, match="does not match the file name"):
        load_profiles(tmp_path)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (('[command]\nbase = ["acp"]', '[command]\nbase = ["--x={oops}"]'), "unknown placeholders"),
        (("[permissions.edit]", "[permissions.nope]"), "permissions"),
        (("protocol_version = 1", "protocol_version = 0"), "greater than or equal to 1"),
        (
            ('display_name = "Fake ACP"', 'display_name = "Fake ACP"\nprotocol = "x"'),
            "Extra inputs",
        ),
    ],
)
def test_invalid_profiles_name_the_problem(change: tuple[str, str], message: str) -> None:
    with pytest.raises(UserError, match=message):
        parse_profile_text("thing", FAKE_ACP_PROFILE.replace(*change), "thing.toml")


def test_missing_acp_table_is_rejected() -> None:
    text = FAKE_ACP_PROFILE.replace("[acp]\nprotocol_version = 1\n", "")
    text = text.replace('mode_category = "mode"\neffort_category = "thought_level"\n', "")
    with pytest.raises(UserError, match="acp"):
        parse_profile_text("thing", text, "thing.toml")


def test_render_args_drops_arguments_without_a_value() -> None:
    assert render_args(["acp", "--model={model}"], {"model": None}) == ["acp"]
    assert render_args(["acp", "--model={model}"], {"model": "m1"}) == ["acp", "--model=m1"]
