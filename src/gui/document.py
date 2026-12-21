"""The workflow being edited: changes, undo and redo, problems, and YAML.

The document holds the workflow as plain data, the way it reads from YAML, so a
half-built workflow can be held and saved. Every change goes through a method
here and can be undone. The window only shows the document and calls these
methods; it never changes the data itself.
"""

from __future__ import annotations

import copy
import re
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import yaml

from src.engine.spec import (
    END,
    NODE_ID_PATTERN,
    NODE_MODELS,
    RESERVED,
    SPEC_VERSION,
    START,
    EdgeSpec,
    Problem,
    Workflow,
    workflow_problems,
)
from src.gui.layout import Point
from src.utils.errors import UserError

_ENDS = (START, END)
_EMPTY: tuple[object, ...] = (None, "", [], {}, ())

_WORKFLOW_KEYS = tuple(Workflow.model_fields)
_EDGE_KEYS = tuple(field.alias or name for name, field in EdgeSpec.model_fields.items())
_SHARED_NODE_KEYS = tuple(
    key
    for key in next(iter(NODE_MODELS.values())).model_fields
    if key != "type" and all(key in model.model_fields for model in NODE_MODELS.values())
)

_TEMPLATE_PART = re.compile(r"\{\{.*?\}\}|\{%.*?%\}", re.DOTALL)


class EditError(UserError):
    """A change that can never be right, such as an edge into ``start``."""


class WorkflowDocument:
    """A workflow being edited, with its node positions.

    Parameters
    ----------
    data
        The workflow as read from YAML: a mapping with ``nodes`` and ``edges``.
    positions
        Where each node is drawn, by node id (``start`` and ``end`` included).

    Raises
    ------
    EditError
        If ``nodes`` or ``edges`` do not have a shape that can be edited.
    """

    def __init__(self, data: dict[str, Any], positions: dict[str, Point] | None = None) -> None:
        self._data = _editable(data)
        self._positions: dict[str, Point] = dict(positions or {})
        self._undo: list[_State] = []
        self._redo: list[_State] = []
        self._saved = self._state()

    @classmethod
    def new(cls, name: str) -> WorkflowDocument:
        """Start an empty workflow: only ``start`` and ``end``."""
        return cls({"version": SPEC_VERSION, "name": name, "nodes": {}, "edges": []})

    @classmethod
    def from_yaml(
        cls, text: str, source: str, positions: dict[str, Point] | None = None
    ) -> WorkflowDocument:
        """Open workflow YAML for editing, even when it has problems.

        Raises
        ------
        EditError
            If the text is not YAML, not a mapping, or its nodes or edges cannot be edited.
        """
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as error:
            raise EditError(f"{source}: invalid YAML: {error}") from error
        if not isinstance(data, dict):
            raise EditError(f"{source}: a workflow must be a YAML mapping")
        try:
            return cls(data, positions)
        except EditError as error:
            raise EditError(f"{source}: {error}") from error

    # What is there

    @property
    def data(self) -> dict[str, Any]:
        """A copy of the whole workflow data."""
        return copy.deepcopy(self._data)

    @property
    def name(self) -> str:
        """The workflow's name."""
        return str(self._data.get("name", ""))

    @property
    def node_ids(self) -> list[str]:
        """Node ids in file order, without ``start`` and ``end``."""
        return list(self._data["nodes"])

    def node(self, node_id: str) -> dict[str, Any]:
        """Return a copy of one node's fields.

        Raises
        ------
        EditError
            If there is no such node.
        """
        self._require_node(node_id)
        fields: dict[str, Any] = copy.deepcopy(self._data["nodes"][node_id])
        return fields

    @property
    def edges(self) -> list[dict[str, Any]]:
        """A copy of every edge, in file order."""
        edges: list[dict[str, Any]] = copy.deepcopy(self._data["edges"])
        return edges

    @property
    def positions(self) -> dict[str, Point]:
        """Where each node is drawn."""
        return dict(self._positions)

    def problems(self) -> list[Problem]:
        """Everything ``openagent validate`` would report, each with its node or edge."""
        return workflow_problems(self._data)

    def closes_cycle(self, source: str, target: str) -> bool:
        """Whether a new edge from ``source`` to ``target`` would go back to an earlier node."""
        if source == target:
            return True
        forward: dict[str, list[str]] = {}
        for edge in self._data["edges"]:
            if not edge.get("loop"):
                forward.setdefault(str(edge.get("from")), []).append(str(edge.get("to")))
        seen = {target}
        queue = deque([target])
        while queue:
            for nxt in forward.get(queue.popleft(), []):
                if nxt == source:
                    return True
                if nxt not in seen:
                    seen.add(nxt)
                    queue.append(nxt)
        return False

    # Changes

    def add_node(self, kind: str, node_id: str | None = None, at: Point | None = None) -> str:
        """Add a node of type ``kind`` (``agent``, ``shell`` or ``human``) and return its id.

        Without ``node_id``, the id is the type, numbered when taken: ``agent``, ``agent_2``.

        Raises
        ------
        EditError
            If the type is unknown, or the id is invalid or taken.
        """
        if kind not in NODE_MODELS:
            raise EditError(f"unknown node type {kind!r}; choose {', '.join(NODE_MODELS)}")
        new_id = node_id if node_id is not None else self._free_id(kind)
        self._check_new_id(new_id)
        with self._change():
            self._data["nodes"][new_id] = {"type": kind}
            if at is not None:
                self._positions[new_id] = at
        return new_id

    def remove_node(self, node_id: str) -> None:
        """Remove a node and its edges. A loop that went on to it on max now fails.

        Raises
        ------
        EditError
            For ``start``, ``end``, or a node that does not exist.
        """
        if node_id in _ENDS:
            raise EditError(f"{node_id} cannot be removed")
        self._require_node(node_id)
        with self._change():
            del self._data["nodes"][node_id]
            self._data["edges"] = [
                edge
                for edge in self._data["edges"]
                if node_id not in (edge.get("from"), edge.get("to"))
            ]
            for edge in self._data["edges"]:
                loop = edge.get("loop")
                if isinstance(loop, dict) and loop.get("on_max") == node_id:
                    loop["on_max"] = "fail"
            self._positions.pop(node_id, None)

    def rename_node(self, old: str, new: str) -> None:
        """Rename a node everywhere: edges, ``on_max``, positions, and references in text.

        A reference is ``old.something`` inside ``{{ }}`` or ``{% %}``, or in a ``when``.

        Raises
        ------
        EditError
            For ``start`` or ``end``, an unknown node, or an invalid or taken new id.
        """
        if old in _ENDS:
            raise EditError(f"{old} cannot be renamed")
        self._require_node(old)
        if new == old:
            return
        self._check_new_id(new)
        with self._change():
            self._data["nodes"] = {
                (new if key == old else key): _rename_in_templates(value, old, new)
                for key, value in self._data["nodes"].items()
            }
            for edge in self._data["edges"]:
                for end in ("from", "to"):
                    if edge.get(end) == old:
                        edge[end] = new
                if isinstance(edge.get("when"), str):
                    edge["when"] = _rename_reference(edge["when"], old, new)
                loop = edge.get("loop")
                if isinstance(loop, dict) and loop.get("on_max") == old:
                    loop["on_max"] = new
            if old in self._positions:
                self._positions[new] = self._positions.pop(old)

    def set_node_field(self, node_id: str, field: str, value: Any) -> None:
        """Set one field of a node; an empty value removes the field.

        Raises
        ------
        EditError
            For an unknown node, or for ``type`` (remove the node and add a new one).
        """
        self._require_node(node_id)
        if field == "type":
            raise EditError("a node's type cannot change; add a new node instead")
        with self._change():
            _set(self._data["nodes"][node_id], field, value)

    def move_node(self, node_id: str, at: Point) -> None:
        """Place a node (``start`` and ``end`` too) on the canvas.

        Raises
        ------
        EditError
            If there is no such node.
        """
        if node_id not in _ENDS:
            self._require_node(node_id)
        with self._change():
            self._positions[node_id] = at

    def connect(
        self, source: str, target: str, when: str | None = None, loop_max: int | None = None
    ) -> int:
        """Add an edge and return its index.

        An edge that goes back to an earlier node must be a loop: pass ``loop_max``.

        Raises
        ------
        EditError
            For an edge into ``start`` or out of ``end``, an unknown node, or a
            backward edge without ``loop_max``.
        """
        if target == START or source == END:
            raise EditError("nothing leaves end and nothing enters start")
        for node_id in (source, target):
            if node_id not in _ENDS:
                self._require_node(node_id)
        if loop_max is None and self.closes_cycle(source, target):
            raise EditError(
                f"an edge from {source} to {target} goes back to an earlier node; "
                "make it a loop and give it a max"
            )
        edge: dict[str, Any] = {"from": source, "to": target}
        if when:
            edge["when"] = when
        if loop_max is not None:
            edge["loop"] = {"max": loop_max}
        with self._change():
            self._data["edges"].append(edge)
        return len(self._data["edges"]) - 1

    def remove_edge(self, index: int) -> None:
        """Remove one edge.

        Raises
        ------
        EditError
            If there is no edge with that index.
        """
        self._require_edge(index)
        with self._change():
            del self._data["edges"][index]

    def set_edge_field(self, index: int, field: str, value: Any) -> None:
        """Set ``when`` or ``loop`` of an edge; an empty value removes it.

        Raises
        ------
        EditError
            For an unknown edge, or for ``from`` and ``to`` (connect a new edge instead).
        """
        self._require_edge(index)
        if field in ("from", "to"):
            raise EditError("an edge's ends cannot change; connect a new edge instead")
        with self._change():
            _set(self._data["edges"][index], field, value)

    def set_workflow_field(self, field: str, value: Any) -> None:
        """Set a top-level field (name, description, inputs, defaults); empty removes it.

        Raises
        ------
        EditError
            For ``nodes`` and ``edges``, which change through the node and edge methods.
        """
        if field in ("nodes", "edges"):
            raise EditError(f"{field} change through adding, removing and connecting")
        with self._change():
            _set(self._data, field, value)

    # Undo, redo, saved

    @property
    def can_undo(self) -> bool:
        """Whether there is a change to undo."""
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        """Whether there is an undone change to redo."""
        return bool(self._redo)

    def undo(self) -> bool:
        """Undo the last change; ``False`` if there was none."""
        return self._step(self._undo, self._redo)

    def redo(self) -> bool:
        """Redo the last undone change; ``False`` if there was none."""
        return self._step(self._redo, self._undo)

    @property
    def is_modified(self) -> bool:
        """Whether the workflow or its positions differ from the last save."""
        return self._state() != self._saved

    def mark_saved(self) -> None:
        """Remember the current state as saved."""
        self._saved = self._state()

    def to_yaml(self) -> str:
        """Write the workflow as YAML: keys in schema order, long text as ``|`` blocks."""
        text = yaml.dump(
            _ordered(self._data),
            Dumper=_Dumper,
            sort_keys=False,
            allow_unicode=True,
            width=_NO_WRAP,
        )
        return _spaced(text)

    # Inside

    def _state(self) -> _State:
        return copy.deepcopy(self._data), dict(self._positions)

    @contextmanager
    def _change(self) -> Iterator[None]:
        before = self._state()
        try:
            yield
        except BaseException:
            self._data, self._positions = before
            raise
        if self._state() != before:
            self._undo.append(before)
            self._redo.clear()

    def _step(self, source: list[_State], target: list[_State]) -> bool:
        if not source:
            return False
        target.append(self._state())
        data, positions = source.pop()
        self._data, self._positions = copy.deepcopy(data), dict(positions)
        return True

    def _require_node(self, node_id: str) -> None:
        if node_id not in self._data["nodes"]:
            raise EditError(f"no node {node_id!r}")

    def _require_edge(self, index: int) -> None:
        if not 0 <= index < len(self._data["edges"]):
            raise EditError(f"no edge {index + 1}")

    def _check_new_id(self, node_id: str) -> None:
        if node_id in RESERVED:
            raise EditError(f'"{node_id}" is a reserved name and cannot be a node')
        if not re.fullmatch(NODE_ID_PATTERN, node_id):
            raise EditError(
                f"{node_id!r} is not a valid node id: start with a lowercase letter, "
                "then lowercase letters, digits or _"
            )
        if node_id in self._data["nodes"]:
            raise EditError(f"there is already a node {node_id!r}")

    def _free_id(self, kind: str) -> str:
        taken = set(self._data["nodes"]) | RESERVED
        if kind not in taken:
            return kind
        number = 2
        while f"{kind}_{number}" in taken:
            number += 1
        return f"{kind}_{number}"


_State = tuple[dict[str, Any], dict[str, Point]]
_NO_WRAP = 1 << 16


def _editable(data: dict[str, Any]) -> dict[str, Any]:
    data = copy.deepcopy(data)
    nodes = data.setdefault("nodes", {})
    if nodes is None:
        nodes = data["nodes"] = {}
    if not isinstance(nodes, dict) or not all(isinstance(n, dict) for n in nodes.values()):
        raise EditError("nodes must be a mapping from node id to its fields")
    data["nodes"] = {str(key): value for key, value in nodes.items()}
    edges = data.setdefault("edges", [])
    if edges is None:
        edges = data["edges"] = []
    if not isinstance(edges, list) or not all(isinstance(e, dict) for e in edges):
        raise EditError("edges must be a list of mappings with from and to")
    return data


def _set(target: dict[str, Any], field: str, value: Any) -> None:
    if value in _EMPTY:
        target.pop(field, None)
    else:
        target[field] = copy.deepcopy(value)


def _rename_reference(text: str, old: str, new: str) -> str:
    return re.sub(rf"(?<![\w.]){re.escape(old)}(?=\.)", new, text)


def _rename_in_templates(value: Any, old: str, new: str) -> Any:
    if isinstance(value, str):
        return _TEMPLATE_PART.sub(lambda part: _rename_reference(part.group(0), old, new), value)
    if isinstance(value, list):
        return [_rename_in_templates(item, old, new) for item in value]
    if isinstance(value, dict):
        return {key: _rename_in_templates(item, old, new) for key, item in value.items()}
    return value


def _in_order(mapping: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    known = {key: mapping[key] for key in keys if key in mapping}
    return known | {key: value for key, value in mapping.items() if key not in known}


def _ordered(data: dict[str, Any]) -> dict[str, Any]:
    result = _in_order(data, _WORKFLOW_KEYS)
    result["nodes"] = {
        node_id: _in_order(fields, _node_keys(fields.get("type")))
        for node_id, fields in data["nodes"].items()
    }
    result["edges"] = [_FlowMap(_in_order(edge, _EDGE_KEYS)) for edge in data["edges"]]
    return result


def _node_keys(kind: object) -> tuple[str, ...]:
    model = NODE_MODELS.get(str(kind))
    if model is None:
        return ("type",)
    own = tuple(k for k in model.model_fields if k != "type" and k not in _SHARED_NODE_KEYS)
    return ("type", *own, *_SHARED_NODE_KEYS)


class _FlowMap(dict[str, Any]):
    """A mapping written on one line: ``{from: a, to: b}``."""


class _Dumper(yaml.SafeDumper):
    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        """Indent lists under their key, as people write them."""
        super().increase_indent(flow, False)


_SPACED_SECTIONS = ("inputs", "defaults", "nodes", "edges")


def _spaced(text: str) -> str:
    """Put a blank line before each section and between nodes, like a hand-written file."""
    lines: list[str] = []
    section = ""
    for line in text.splitlines():
        if line[:1].strip():
            section = line.split(":", 1)[0]
            if section in _SPACED_SECTIONS:
                lines.append("")
        elif (
            section == "nodes"
            and line.startswith("  ")
            and line[2:3].strip()
            and not lines[-1].startswith("nodes:")
        ):
            lines.append("")
        lines.append(line)
    return "\n".join(lines) + "\n"


def _represent_str(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


def _represent_flow(dumper: yaml.SafeDumper, value: _FlowMap) -> yaml.MappingNode:
    return dumper.represent_mapping("tag:yaml.org,2002:map", value.items(), flow_style=True)


_Dumper.add_representer(str, _represent_str)
_Dumper.add_representer(_FlowMap, _represent_flow)
