"""Placing nodes on the workflow maker's canvas."""

from __future__ import annotations

from itertools import combinations
from pathlib import Path

import pytest

from src.config.paths import SHIPPED_WORKFLOWS_DIR
from src.gui.document import WorkflowDocument
from src.gui.layout import COLUMN_GAP, ROW_GAP, Point, auto_layout, place_missing

CHAIN = [("start", "a", False), ("a", "b", False), ("b", "end", False), ("b", "a", True)]


def _edges(doc: WorkflowDocument) -> list[tuple[str, str, bool]]:
    return [(str(e["from"]), str(e["to"]), bool(e.get("loop"))) for e in doc.edges]


def _apart(positions: dict[str, Point]) -> bool:
    return all(
        abs(p[0] - q[0]) >= COLUMN_GAP or abs(p[1] - q[1]) >= ROW_GAP
        for p, q in combinations(positions.values(), 2)
    )


def test_a_chain_goes_left_to_right_and_loops_do_not_move_columns() -> None:
    positions = auto_layout(["a", "b"], CHAIN)
    assert positions == {
        "start": (0.0, 0.0),
        "a": (COLUMN_GAP, 0.0),
        "b": (2 * COLUMN_GAP, 0.0),
        "end": (3 * COLUMN_GAP, 0.0),
    }


def test_parallel_nodes_share_a_column_centred() -> None:
    edges = [("start", "x", False), ("start", "y", False), ("x", "end", False), ("y", "end", False)]
    positions = auto_layout(["x", "y"], edges)
    assert positions["x"] == (COLUMN_GAP, -ROW_GAP / 2)
    assert positions["y"] == (COLUMN_GAP, ROW_GAP / 2)
    assert positions["end"][0] == 2 * COLUMN_GAP


def test_unreached_nodes_go_below() -> None:
    positions = auto_layout(["a", "lost"], [("start", "a", False)])
    assert positions["lost"][1] > positions["a"][1]
    assert _apart(positions)


def test_an_empty_workflow_places_start_and_end() -> None:
    positions = auto_layout([], [])
    assert positions["start"][0] < positions["end"][0]


@pytest.mark.parametrize("path", sorted(SHIPPED_WORKFLOWS_DIR.glob("*.yaml")), ids=lambda p: p.stem)
def test_every_shipped_workflow_gets_a_place_for_each_node(path: Path) -> None:
    doc = WorkflowDocument.from_yaml(path.read_text(encoding="utf-8"), str(path))
    positions = auto_layout(doc.node_ids, _edges(doc))
    assert set(positions) == {*doc.node_ids, "start", "end"}
    assert _apart(positions)
    assert positions["start"][0] < positions["end"][0]


def test_place_missing_keeps_given_places_and_drops_gone_nodes() -> None:
    given = {"a": (500.0, 500.0), "gone": (1.0, 1.0)}
    positions = place_missing(given, ["a", "b"], CHAIN)
    assert positions["a"] == (500.0, 500.0)
    assert "gone" not in positions
    assert set(positions) == {"start", "a", "b", "end"}


def test_place_missing_moves_a_new_node_off_an_occupied_spot() -> None:
    taken = auto_layout(["a"], [("start", "a", False)])
    positions = place_missing(taken, ["a", "b"], [("start", "a", False), ("start", "b", False)])
    assert _apart(positions)
