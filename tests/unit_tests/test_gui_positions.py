"""Node positions, kept apart from the workflow file."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from src.config.paths import resolve_paths
from src.gui.positions import PositionStore


@pytest.fixture
def store(tmp_path: Path) -> PositionStore:
    return PositionStore(tmp_path / "data" / "layouts")


def test_save_and_load(store: PositionStore, tmp_path: Path) -> None:
    workflow = tmp_path / "flows" / "mine.yaml"
    store.save(workflow, {"start": (0.0, 0.0), "plan": (220.5, -70.0)})
    assert store.load(workflow) == {"start": (0.0, 0.0), "plan": (220.5, -70.0)}
    saved = store.file_for(workflow)
    assert saved.parent == store.folder
    assert saved.name.startswith("mine-")
    assert stat.S_IMODE(os.stat(saved).st_mode) == 0o600


def test_two_files_with_one_name_do_not_share_positions(
    store: PositionStore, tmp_path: Path
) -> None:
    first, second = tmp_path / "a" / "flow.yaml", tmp_path / "b" / "flow.yaml"
    store.save(first, {"x": (1.0, 1.0)})
    assert store.file_for(first) != store.file_for(second)
    assert store.load(second) == {}


def test_missing_file_gives_no_positions(store: PositionStore, tmp_path: Path) -> None:
    assert store.load(tmp_path / "never.yaml") == {}


@pytest.mark.parametrize(
    "content",
    ["not json", "[1, 2]", '{"a": [1]}', '{"a": ["x", 2]}', '{"a": [true, 2]}', '{"a": [NaN, 1]}'],
)
def test_a_broken_file_gives_no_positions_for_what_is_broken(
    store: PositionStore, tmp_path: Path, content: str
) -> None:
    workflow = tmp_path / "w.yaml"
    store.folder.mkdir(parents=True)
    store.file_for(workflow).write_text(content, encoding="utf-8")
    assert store.load(workflow) == {}


def test_good_entries_survive_next_to_broken_ones(store: PositionStore, tmp_path: Path) -> None:
    workflow = tmp_path / "w.yaml"
    store.folder.mkdir(parents=True)
    store.file_for(workflow).write_text('{"a": [1, 2], "b": "x"}', encoding="utf-8")
    assert store.load(workflow) == {"a": (1.0, 2.0)}


def test_layouts_live_in_the_data_folder(tmp_path: Path) -> None:
    paths = resolve_paths({"OPENAGENT_DATA_DIR": str(tmp_path / "d"), "OPENAGENT_CONFIG_DIR": "c"})
    assert paths.layouts_dir == tmp_path / "d" / "layouts"
