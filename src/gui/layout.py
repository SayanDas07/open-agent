"""Place nodes on the canvas: columns by distance from ``start``, left to right."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable

from src.engine.spec import END, START

Point = tuple[float, float]
"""A place on the canvas: ``(x, y)``."""

COLUMN_GAP = 220.0
"""Distance between two columns; wider than a node."""
ROW_GAP = 140.0
"""Distance between two nodes in one column; taller than a node."""


def auto_layout(
    node_ids: Iterable[str], edges: Iterable[tuple[str, str, bool]]
) -> dict[str, Point]:
    """Place every node, ``start`` and ``end`` included.

    Parameters
    ----------
    node_ids
        The workflow's nodes, without ``start`` and ``end``, in file order.
    edges
        ``(from, to, is_loop)`` for each edge. Loop edges do not decide columns.

    Returns
    -------
    dict
        A position for each node. A node is one column right of the nearest node that
        leads to it. ``end`` is right of everything. Nodes nothing reaches go in a row
        below the rest.
    """
    ids = list(node_ids)
    forward: dict[str, list[str]] = {}
    for source, target, is_loop in edges:
        if not is_loop:
            forward.setdefault(source, []).append(target)

    column = {START: 0}
    queue = deque([START])
    while queue:
        current = queue.popleft()
        for nxt in forward.get(current, []):
            if nxt not in column and nxt != END:
                column[nxt] = column[current] + 1
                queue.append(nxt)

    reached = [node_id for node_id in ids if node_id in column]
    last = max((column[node_id] for node_id in reached), default=0) + 1
    columns: dict[int, list[str]] = {0: [START], last: [END]}
    for node_id in reached:
        columns.setdefault(column[node_id], []).append(node_id)

    positions: dict[str, Point] = {}
    tallest = max(len(members) for members in columns.values())
    for index, members in columns.items():
        for row, node_id in enumerate(members):
            positions[node_id] = (index * COLUMN_GAP, (row - (len(members) - 1) / 2) * ROW_GAP)

    below = (tallest / 2 + 1) * ROW_GAP
    for offset, node_id in enumerate(n for n in ids if n not in column):
        positions[node_id] = ((offset + 1) * COLUMN_GAP, below)
    return positions


def place_missing(
    positions: dict[str, Point],
    node_ids: Iterable[str],
    edges: Iterable[tuple[str, str, bool]],
) -> dict[str, Point]:
    """Keep the given positions and place only the nodes that have none.

    A placed node that would sit on another moves down until it is free. Positions of
    nodes that no longer exist are dropped.
    """
    ids = list(node_ids)
    wanted = {*ids, START, END}
    kept = {node_id: at for node_id, at in positions.items() if node_id in wanted}
    suggested = auto_layout(ids, edges)
    for node_id in [START, *ids, END]:
        if node_id in kept:
            continue
        x, y = suggested[node_id]
        while any(_overlaps((x, y), other) for other in kept.values()):
            y += ROW_GAP
        kept[node_id] = (x, y)
    return kept


def _overlaps(a: Point, b: Point) -> bool:
    return abs(a[0] - b[0]) < COLUMN_GAP and abs(a[1] - b[1]) < ROW_GAP
