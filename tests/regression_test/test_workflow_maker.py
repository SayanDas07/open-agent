"""What the workflow maker must not change: validation text, and the shipped workflows."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from src.config.paths import SHIPPED_WORKFLOWS_DIR
from src.engine.spec import parse_workflow
from src.gui.document import WorkflowDocument
from src.utils.errors import UserError

SHIPPED = sorted(SHIPPED_WORKFLOWS_DIR.glob("*.yaml"))

# Recorded from `parse_workflow` before problems learned their nodes and edges.
BROKEN = {
    "graph": (
        """
version: 1
name: broken
inputs: {who: string}
defaults: {model: "{{ inputs.nobody }}"}
nodes:
  a: {type: agent, task: do a, agent: alpha, session: s, output_schema: {v: {kind: x}}}
  b: {type: agent, task: do b, agent: beta, session: s, model: "{{ inputs.other }}"}
  c: {type: agent, task: do c, wait: all}
  lost: {type: shell, run: "true"}
edges:
  - {from: start, to: a}
  - {from: a, to: b}
  - {from: b, to: a}
  - {from: b, to: c}
""",
        """w.yaml: invalid workflow graph:
  node 'lost' cannot be reached from start
  end cannot be reached from start
  cycle without a loop edge: a -> b -> a (mark the edge going back with loop: {max: N})
  {{ inputs.nobody }} refers to an input the workflow does not declare
  {{ inputs.other }} refers to an input the workflow does not declare
  node 'a' output 'v': unknown keyword 'kind'
  node 'a' output 'v': needs a type or an enum
  node 'c' has no agent (set agent, or defaults.agent)
  node 'c' waits for all inputs but has fewer than two
  session 's' is shared by different agents: alpha, beta""",
    ),
    "edges": (
        """
version: 1
name: broken
nodes:
  a: {type: shell, run: "true"}
edges:
  - {from: start, to: a}
  - {from: a, to: ghost}
  - {from: end, to: start}
  - {from: a, to: end, loop: {max: 2, on_max: nowhere}}
""",
        """w.yaml: invalid workflow graph:
  edge 2 (a -> ghost): unknown node 'ghost'
  edge 3 (end -> start): unknown node 'end'
  edge 3 (end -> start): unknown node 'start'
  edge 3 (end -> start): nothing leaves end and nothing enters start
  edge 4 (a -> end): on_max must be fail, continue or a node, not 'nowhere'""",
    ),
    "schema": (
        """
version: 1
name: broken
nodes:
  a: {type: agent, task: ""}
  b: {type: robot}
edges:
  - {from: start, to: a, extra: 1}
""",
        "w.yaml: invalid workflow:\n"
        "  nodes.a.agent.task: String should have at least 1 character\n"
        "  nodes.b: Input tag 'robot' found using 'type' does not match any of the expected "
        "tags: 'agent', 'shell', 'human'\n"
        "  edges.0.extra: Extra inputs are not permitted",
    ),
}


@pytest.mark.parametrize("name", BROKEN)
def test_validation_text_is_unchanged(name: str) -> None:
    text, expected = BROKEN[name]
    with pytest.raises(UserError) as caught:
        parse_workflow(text, "w.yaml")
    assert str(caught.value) == expected


@pytest.mark.parametrize("name", BROKEN)
def test_the_maker_shows_the_lines_validate_prints(name: str) -> None:
    text, expected = BROKEN[name]
    doc = WorkflowDocument.from_yaml(text, "w.yaml")
    assert [p.message for p in doc.problems()] == [
        line.strip() for line in expected.splitlines()[1:]
    ]


@pytest.mark.parametrize("path", SHIPPED, ids=lambda p: p.stem)
def test_every_shipped_workflow_survives_a_round_trip(path: Path) -> None:
    original = path.read_text(encoding="utf-8")
    written = WorkflowDocument.from_yaml(original, str(path)).to_yaml()
    assert parse_workflow(written, "written.yaml") == parse_workflow(original, str(path))
    assert WorkflowDocument.from_yaml(written, "written.yaml").to_yaml() == written


def test_the_shipped_library_is_not_changed_by_editing() -> None:
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in SHIPPED}
    for path in SHIPPED:
        doc = WorkflowDocument.from_yaml(path.read_text(encoding="utf-8"), str(path))
        doc.add_node("shell", "extra")
        doc.to_yaml()
    after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in SHIPPED}
    assert after == before
