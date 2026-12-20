"""Settings, paths, executable lookup and durations."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from src.config.paths import resolve_paths
from src.config.settings import load_settings, parse_settings
from src.discovery.executables import find_executable
from src.utils.duration import format_duration, parse_duration
from src.utils.errors import UserError

# --- settings ----------------------------------------------------------------

DEFAULTS = parse_settings("", "test")


def test_missing_file_means_defaults(tmp_path: Path) -> None:
    assert load_settings(tmp_path / "nope.toml") == DEFAULTS


def test_empty_file_means_defaults() -> None:
    assert parse_settings("", "config.toml") == DEFAULTS


def test_full_example_parses() -> None:
    settings = parse_settings(
        """
        [agents.alpha]
        binary = "/opt/alpha"
        efforts = ["low", "high"]

        [[agents.alpha.models]]
        id = "large-model-2"
        description = "1M context"
        efforts = ["high", "max"]

        [[agents.alpha.models]]
        id = "new-model"
        """,
        "config.toml",
    )
    alpha = settings.agents["alpha"]
    assert alpha.binary == "/opt/alpha"
    assert alpha.efforts == ("low", "high")
    assert alpha.models[0].efforts == ("high", "max")
    assert alpha.models[1].efforts is None  # inherits the agent's levels


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("agents = [", "invalid TOML"),
        ("[agents.alpha]\nbinry = 'x'", "binry"),
        ("[agents.alpha]\nefforts = []", "efforts"),
        ("[agents.alpha]\nefforts = ['HIGH']", "efforts"),
        ("[[agents.alpha.models]]\nid = '--danger'", "id"),
        ("unknown_top_level = 1", "unknown_top_level"),
    ],
)
def test_invalid_settings_name_the_problem(text: str, fragment: str) -> None:
    with pytest.raises(UserError, match=r"config\.toml") as error:
        parse_settings(text, "config.toml")
    assert fragment in str(error.value)


# --- paths -------------------------------------------------------------------


def test_paths_honour_overrides(tmp_path: Path) -> None:
    paths = resolve_paths(
        {"OPENAGENT_CONFIG_DIR": str(tmp_path / "c"), "OPENAGENT_DATA_DIR": str(tmp_path / "d")}
    )
    assert paths.config_file == tmp_path / "c" / "config.toml"
    assert paths.database == tmp_path / "d" / "state.db"
    assert paths.runs_dir == tmp_path / "d" / "runs"


def test_paths_default_to_xdg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    paths = resolve_paths({})
    assert paths.config_file == tmp_path / "cfg" / "openagent" / "config.toml"
    assert paths.data_dir == tmp_path / "share" / "openagent"


# --- executables -------------------------------------------------------------


def make_executable(path: Path, executable: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    if executable:
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_finds_first_match_on_path(tmp_path: Path) -> None:
    first = make_executable(tmp_path / "a" / "tool")
    make_executable(tmp_path / "b" / "tool")
    path_env = os.pathsep.join([str(tmp_path / "a"), str(tmp_path / "b")])
    assert find_executable("tool", path_env) == str(first)


def test_skips_non_executable_files(tmp_path: Path) -> None:
    make_executable(tmp_path / "a" / "tool", executable=False)
    good = make_executable(tmp_path / "b" / "tool")
    path_env = os.pathsep.join([str(tmp_path / "a"), str(tmp_path / "b")])
    assert find_executable("tool", path_env) == str(good)


def test_ignores_relative_and_empty_path_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_executable(tmp_path / "tool")
    monkeypatch.chdir(tmp_path)
    assert find_executable("tool", f"{os.pathsep}.{os.pathsep}relative") is None


def test_explicit_path(tmp_path: Path) -> None:
    tool = make_executable(tmp_path / "x" / "tool")
    assert find_executable(str(tool), None) == str(tool)
    assert find_executable(str(tmp_path / "missing"), None) is None


# --- durations ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("20m", 1200), ("90s", 90), ("1h30m", 5400), ("500ms", 0.5), (" 2h ", 7200)],
)
def test_parse_duration(text: str, seconds: float) -> None:
    assert parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["", "20", "m", "1.5h", "-5m", "0s", "5 m"])
def test_invalid_durations(text: str) -> None:
    with pytest.raises(UserError):
        parse_duration(text)


@pytest.mark.parametrize(("seconds", "text"), [(0.85, "850ms"), (12.34, "12.3s"), (245, "4m 05s")])
def test_format_duration(seconds: float, text: str) -> None:
    assert format_duration(seconds) == text


def test_unknown_agent_in_config_is_rejected_when_adapters_are_built() -> None:
    from src.adapters.registry import create_registry

    settings = parse_settings("[agents.ghost]\nbinary = 'x'", "config.toml")
    with pytest.raises(UserError, match="unknown agent"):
        create_registry({}, settings, {})


def test_every_tunable_has_a_shipped_default() -> None:
    defaults = parse_settings("", "test")
    assert defaults.exec.timeout == 1200
    assert defaults.processes.kill_grace > 0
    assert defaults.run.shell


def test_user_config_overrides_one_key_and_keeps_the_rest() -> None:
    settings = parse_settings("[exec]\ntimeout = '45m'", "config.toml")
    assert settings.exec.timeout == 2700
    assert settings.exec.session == parse_settings("", "x").exec.session
