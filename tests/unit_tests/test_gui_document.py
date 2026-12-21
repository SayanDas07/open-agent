"""The workflow maker's document: changes, undo and redo, problems and YAML."""

from __future__ import annotations

from collections.abc import Callable

import pytest
import yaml

from src.engine.spec import AgentNode, parse_workflow
from src.gui.document import EditError, WorkflowDocument

BASE = """
version: 1
name: t
defaults: {agent: alpha}
nodes:
  plan:
    type: agent
    task: |
      Plan it.
  code:
    type: agent
    task: |
      Follow {{ plan.output }}.
      {% if test.stderr %}It failed: {{ test.stderr }}{% endif %}
    verify: ["echo {{ plan.output }}"]
  test: {type: shell, run: pytest -q}
edges:
  - {from: start, to: plan}
  - {from: plan, to: code}
  - {from: code, to: test}
  - {from: test, to: end, when: "test.exit_code == 0"}
  - {from: test, to: code, when: "test.exit_code != 0", loop: {max: 3, on_max: plan}}
"""


@pytest.fixture
def doc() -> WorkflowDocument:
    return WorkflowDocument.from_yaml(BASE, "t.yaml")


def _modified(doc: WorkflowDocument) -> bool:
    """Read the flag fresh; mypy would keep an earlier assert's narrowing."""
    return doc.is_modified


def _pairs(doc: WorkflowDocument) -> list[tuple[str, str]]:
    return [(e["from"], e["to"]) for e in doc.edges]


# Opening


def test_new_document_has_only_start_and_end() -> None:
    doc = WorkflowDocument.new("mine")
    assert doc.name == "mine"
    assert doc.node_ids == []
    assert doc.edges == []
    assert [p.message for p in doc.problems()] == [
        "nothing leaves start",
        "end cannot be reached from start",
    ]


def test_a_workflow_with_problems_opens(doc: WorkflowDocument) -> None:
    broken = WorkflowDocument.from_yaml(BASE.replace("to: plan}", "to: ghost}"), "t.yaml")
    assert any("unknown node 'ghost'" in p.message for p in broken.problems())
    assert doc.problems() == []


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("a: [", "invalid YAML"),
        ("- a\n- b\n", "must be a YAML mapping"),
        ("nodes: [a, b]\n", "nodes must be a mapping"),
        ("nodes: {}\nedges: {a: b}\n", "edges must be a list"),
    ],
)
def test_what_cannot_be_edited_is_refused(text: str, message: str) -> None:
    with pytest.raises(EditError, match=message):
        WorkflowDocument.from_yaml(text, "t.yaml")


# Nodes


def test_add_node_numbers_taken_ids(doc: WorkflowDocument) -> None:
    assert doc.add_node("agent") == "agent"
    assert doc.add_node("agent") == "agent_2"
    assert doc.add_node("shell", "lint", at=(10.0, 20.0)) == "lint"
    assert doc.node("lint") == {"type": "shell"}
    assert doc.positions["lint"] == (10.0, 20.0)


def test_a_new_node_lists_what_it_still_needs(doc: WorkflowDocument) -> None:
    doc.add_node("human", "ask")
    messages = [p.message for p in doc.problems()]
    assert "nodes.ask.human.prompt: Field required" in messages
    assert [p.nodes for p in doc.problems()] == [("ask",)]


@pytest.mark.parametrize(
    ("kind", "node_id", "message"),
    [
        ("robot", None, "unknown node type 'robot'"),
        ("agent", "end", "reserved name"),
        ("agent", "Bad-Id", "not a valid node id"),
        ("agent", "plan", "already a node 'plan'"),
    ],
)
def test_add_node_refuses(
    doc: WorkflowDocument, kind: str, node_id: str | None, message: str
) -> None:
    with pytest.raises(EditError, match=message):
        doc.add_node(kind, node_id)
    assert not doc.can_undo


def test_remove_node_removes_its_edges_and_resets_on_max(doc: WorkflowDocument) -> None:
    doc.move_node("plan", (1.0, 1.0))
    doc.remove_node("plan")
    assert doc.node_ids == ["code", "test"]
    assert _pairs(doc) == [("code", "test"), ("test", "end"), ("test", "code")]
    assert doc.edges[2]["loop"] == {"max": 3, "on_max": "fail"}
    assert "plan" not in doc.positions


@pytest.mark.parametrize("node_id", ["start", "end"])
def test_start_and_end_cannot_be_removed_or_renamed(doc: WorkflowDocument, node_id: str) -> None:
    with pytest.raises(EditError, match="cannot be removed"):
        doc.remove_node(node_id)
    with pytest.raises(EditError, match="cannot be renamed"):
        doc.rename_node(node_id, "other")


def test_rename_updates_edges_on_max_positions_and_references(doc: WorkflowDocument) -> None:
    doc.move_node("plan", (5.0, 6.0))
    doc.rename_node("plan", "design")
    assert doc.node_ids == ["design", "code", "test"]
    assert _pairs(doc)[:2] == [("start", "design"), ("design", "code")]
    assert doc.edges[4]["loop"]["on_max"] == "design"
    assert doc.positions["design"] == (5.0, 6.0)
    code = doc.node("code")
    assert "Follow {{ design.output }}." in code["task"]
    assert code["verify"] == ["echo {{ design.output }}"]
    assert doc.problems() == []


def test_rename_changes_references_only(doc: WorkflowDocument) -> None:
    doc.set_node_field("code", "task", "test the plan, then {{ test.stdout }} and {{ contest.x }}")
    doc.rename_node("test", "check")
    assert doc.node("code")["task"] == "test the plan, then {{ check.stdout }} and {{ contest.x }}"
    assert doc.edges[3]["when"] == "check.exit_code == 0"
    assert doc.node("check") == {"type": "shell", "run": "pytest -q"}


def test_rename_refuses_a_taken_or_bad_id(doc: WorkflowDocument) -> None:
    with pytest.raises(EditError, match="already a node 'code'"):
        doc.rename_node("plan", "code")
    with pytest.raises(EditError, match="not a valid node id"):
        doc.rename_node("plan", "9lives")
    with pytest.raises(EditError, match="no node 'ghost'"):
        doc.rename_node("ghost", "spirit")


def test_set_node_field_and_empty_removes(doc: WorkflowDocument) -> None:
    doc.set_node_field("plan", "permissions", "read")
    assert doc.node("plan")["permissions"] == "read"
    doc.set_node_field("plan", "permissions", None)
    assert "permissions" not in doc.node("plan")
    doc.set_node_field("code", "verify", [])
    assert "verify" not in doc.node("code")
    with pytest.raises(EditError, match="type cannot change"):
        doc.set_node_field("plan", "type", "shell")


def test_clearing_a_required_field_is_a_problem_on_that_node(doc: WorkflowDocument) -> None:
    doc.set_workflow_field("defaults", None)
    assert {p.message: p.nodes for p in doc.problems()} == {
        "node 'plan' has no agent (set agent, or defaults.agent)": ("plan",),
        "node 'code' has no agent (set agent, or defaults.agent)": ("code",),
    }


# Edges


def test_connect_adds_an_edge(doc: WorkflowDocument) -> None:
    doc.add_node("human", "ask")
    index = doc.connect("plan", "ask", when="plan.output")
    assert doc.edges[index] == {"from": "plan", "to": "ask", "when": "plan.output"}


@pytest.mark.parametrize(
    ("source", "target", "message"),
    [
        ("plan", "start", "nothing enters start"),
        ("end", "plan", "nothing leaves end"),
        ("plan", "ghost", "no node 'ghost'"),
        ("test", "plan", "goes back to an earlier node"),
        ("code", "code", "goes back to an earlier node"),
    ],
)
def test_connect_refuses(doc: WorkflowDocument, source: str, target: str, message: str) -> None:
    with pytest.raises(EditError, match=message):
        doc.connect(source, target)


def test_an_edge_going_back_becomes_a_loop(doc: WorkflowDocument) -> None:
    assert doc.closes_cycle("test", "plan")
    assert not doc.closes_cycle("plan", "test")
    index = doc.connect("test", "plan", loop_max=2)
    assert doc.edges[index]["loop"] == {"max": 2}
    assert doc.problems() == []


def test_edge_fields(doc: WorkflowDocument) -> None:
    doc.set_edge_field(4, "loop", {"max": 5})
    assert doc.edges[4]["loop"] == {"max": 5}
    doc.set_edge_field(3, "when", "")
    assert "when" not in doc.edges[3]
    with pytest.raises(EditError, match="ends cannot change"):
        doc.set_edge_field(0, "to", "code")
    with pytest.raises(EditError, match="no edge 9"):
        doc.set_edge_field(8, "when", "x")
    doc.remove_edge(0)
    assert doc.problems()[0].message == "nothing leaves start"


def test_workflow_fields(doc: WorkflowDocument) -> None:
    doc.set_workflow_field("description", "Plan, code, test.")
    assert doc.data["description"] == "Plan, code, test."
    with pytest.raises(EditError, match="nodes change through"):
        doc.set_workflow_field("nodes", {})


# Undo and redo


CHANGES: list[Callable[[WorkflowDocument], object]] = [
    lambda d: d.add_node("agent", at=(1.0, 2.0)),
    lambda d: d.remove_node("plan"),
    lambda d: d.rename_node("plan", "design"),
    lambda d: d.set_node_field("plan", "model", "m-1"),
    lambda d: d.move_node("start", (9.0, 9.0)),
    lambda d: d.connect("plan", "test"),
    lambda d: d.remove_edge(2),
    lambda d: d.set_edge_field(4, "loop", None),
    lambda d: d.set_workflow_field("name", "renamed"),
]


@pytest.mark.parametrize("change", CHANGES)
def test_undo_and_redo_every_change(
    doc: WorkflowDocument, change: Callable[[WorkflowDocument], object]
) -> None:
    before = (doc.data, doc.positions)
    change(doc)
    after = (doc.data, doc.positions)
    assert after != before
    assert _modified(doc)
    assert doc.undo()
    assert (doc.data, doc.positions) == before
    assert not _modified(doc)
    assert doc.redo()
    assert (doc.data, doc.positions) == after
    assert not doc.redo()


def test_undo_many_then_a_new_change_clears_redo(doc: WorkflowDocument) -> None:
    original = doc.data
    doc.add_node("agent", "review")
    doc.connect("test", "review")
    doc.rename_node("review", "check")
    doc.set_node_field("check", "task", "Check it.")
    doc.move_node("check", (3.0, 4.0))
    for _ in range(5):
        assert doc.undo()
    assert not doc.undo()
    assert doc.data == original
    assert doc.can_redo
    doc.add_node("shell")
    assert not doc.can_redo


def test_a_refused_change_leaves_nothing_behind(doc: WorkflowDocument) -> None:
    with pytest.raises(EditError):
        doc.connect("test", "plan")
    assert not doc.can_undo
    assert not doc.is_modified


def test_a_change_that_changes_nothing_is_not_recorded(doc: WorkflowDocument) -> None:
    doc.set_node_field("plan", "nothing", None)
    doc.rename_node("plan", "plan")
    assert not doc.can_undo


def test_mark_saved(doc: WorkflowDocument) -> None:
    doc.add_node("agent")
    doc.mark_saved()
    assert not doc.is_modified
    doc.undo()
    assert doc.is_modified


# YAML


def test_yaml_keeps_schema_order_and_block_text(doc: WorkflowDocument) -> None:
    doc.set_node_field("plan", "permissions", "read")
    doc.set_workflow_field("description", "d")
    text = doc.to_yaml()
    top = [line.split(":")[0] for line in text.splitlines() if line[:1].strip()]
    assert top == ["version", "name", "description", "defaults", "nodes", "edges"]
    plan = yaml.safe_load(text)["nodes"]["plan"]
    assert list(plan) == ["type", "task", "permissions"]
    assert "    task: |\n      Plan it.\n" in text
    assert "  - {from: start, to: plan}\n" in text


def test_yaml_reads_back_as_the_same_workflow(doc: WorkflowDocument) -> None:
    text = doc.to_yaml()
    assert parse_workflow(text, "out.yaml") == parse_workflow(BASE, "t.yaml")
    assert WorkflowDocument.from_yaml(text, "out.yaml").to_yaml() == text


def test_a_document_built_from_nothing_is_valid() -> None:
    doc = WorkflowDocument.new("built")
    doc.set_workflow_field("defaults", {"agent": "alpha"})
    plan = doc.add_node("agent", "plan")
    doc.set_node_field(plan, "task", "Plan it.\nCarefully.\n")
    doc.connect("start", plan)
    doc.connect(plan, "end")
    workflow = parse_workflow(doc.to_yaml(), "built.yaml")
    node = workflow.nodes["plan"]
    assert isinstance(node, AgentNode)
    assert node.task == "Plan it.\nCarefully.\n"
