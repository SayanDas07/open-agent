"""Workflow files: schema, graph validation, library lookup, templates, outputs."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from src.config.paths import SHIPPED_WORKFLOWS_DIR
from src.engine import outputs
from src.engine.expressions import ExpressionError, build_names, evaluate, render
from src.engine.spec import (
    Problem,
    find_workflow,
    list_workflows,
    load_workflow,
    parse_workflow,
    workflow_problems,
)
from src.utils.errors import UserError

BASE = """
version: 1
name: t
defaults: {agent: alpha}
nodes:
  a: {type: agent, task: do a}
  b: {type: shell, run: "true"}
edges:
  - {from: start, to: a}
  - {from: a, to: b}
  - {from: b, to: end}
"""


def test_shipped_library_is_valid() -> None:
    names = [name for name, _ in list_workflows(Path("/nonexistent"), SHIPPED_WORKFLOWS_DIR)]
    assert {"feature-build", "fix-tests", "plan-build", "second-opinion"} <= set(names)
    for _, path in list_workflows(Path("/nonexistent"), SHIPPED_WORKFLOWS_DIR):
        load_workflow(path)


def test_valid_minimal_workflow() -> None:
    workflow = parse_workflow(BASE, "t.yaml")
    assert [i for i, _ in workflow.outgoing("a")] == [1]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (("to: b}", "to: c}"), "unknown node 'c'"),
        (("- {from: b, to: end}", "- {from: b, to: a}"), "cycle without a loop edge"),
        (("- {from: b, to: end}", "- {from: b, to: a, loop: {max: 2}}"), "end cannot be reached"),
        (("version: 1", "version: 2"), "unsupported workflow version"),
        (("defaults: {agent: alpha}", "defaults: {}"), "has no agent"),
        (("b: {type: shell", "end: {type: shell"), "reserved name"),
        (
            ("a: {type: agent, task: do a}", "a: {type: agent, task: do a, wait: all}"),
            "fewer than two",
        ),
        (("type: shell", "type: robot"), "does not match any of the expected tags"),
    ],
)
def test_graph_problems_are_reported(change: tuple[str, str], message: str) -> None:
    with pytest.raises(UserError, match=message):
        parse_workflow(BASE.replace(*change), "t.yaml")


def test_loop_edges_allow_cycles() -> None:
    text = BASE.replace(
        "- {from: b, to: end}",
        "- {from: b, to: a, when: 'b.exit_code != 0', loop: {max: 3}}\n"
        "  - {from: b, to: end, when: 'b.exit_code == 0'}",
    )
    parse_workflow(text, "t.yaml")


def test_session_shared_by_two_agents_is_rejected() -> None:
    text = BASE.replace(
        "a: {type: agent, task: do a}",
        "a: {type: agent, task: x, session: s}\n"
        "  c: {type: agent, agent: beta, task: y, session: s}",
    )
    text = text.replace("- {from: b, to: end}", "- {from: b, to: c}\n  - {from: c, to: end}")
    with pytest.raises(UserError, match="shared by different agents"):
        parse_workflow(text, "t.yaml")


def test_output_schema_keywords_are_checked() -> None:
    text = BASE.replace("task: do a}", "task: do a, output_schema: {v: {kind: x}}}")
    with pytest.raises(UserError, match="unknown keyword 'kind'"):
        parse_workflow(text, "t.yaml")


def test_find_workflow_prefers_user_files(tmp_path: Path) -> None:
    (tmp_path / "fix-tests.yaml").write_text(BASE)
    assert (
        find_workflow("fix-tests", tmp_path, SHIPPED_WORKFLOWS_DIR)
        == (tmp_path / "fix-tests.yaml").resolve()
    )
    assert (
        find_workflow("plan-build", tmp_path, SHIPPED_WORKFLOWS_DIR).parent == SHIPPED_WORKFLOWS_DIR
    )
    with pytest.raises(UserError, match="no workflow named"):
        find_workflow("nope", tmp_path, SHIPPED_WORKFLOWS_DIR)
    with pytest.raises(UserError, match="not found"):
        find_workflow(str(tmp_path / "missing.yaml"), tmp_path, SHIPPED_WORKFLOWS_DIR)


# --- templates and conditions ---------------------------------------------------


def names() -> dict[str, object]:
    return build_names(
        {"task": "add login"},
        {"id": "r1"},
        ["plan", "test", "review"],
        {"test": {"exit_code": 1, "stdout": "boom"}, "plan": {"output": "the plan"}},
    )


def test_templates_see_inputs_results_and_unrun_nodes() -> None:
    text = render(
        "{{ inputs.task }} / {{ plan.output }}{% if review.issues %}!{% endif %}", names()
    )
    assert text == "add login / the plan"


def test_conditions() -> None:
    assert evaluate("test.exit_code != 0", names())
    assert evaluate("review.verdict is None", names())
    assert not evaluate("test.exit_code == 0 and plan.output", names())


@pytest.mark.parametrize("bad", ["__import__('os')", "test.__class__", "open('x')", "1 +"])
def test_conditions_cannot_escape(bad: str) -> None:
    with pytest.raises(ExpressionError):
        evaluate(bad, names())


def test_templates_are_sandboxed() -> None:
    with pytest.raises(ExpressionError):
        render("{{ plan.__class__.__mro__ }}", names())


# --- structured outputs ------------------------------------------------------------

SCHEMA: dict[str, dict[str, Any]] = {
    "verdict": {"enum": ["pass", "fail"]},
    "issues": {"type": "array", "items": "string"},
}


def test_extract_prefers_the_last_fenced_block() -> None:
    text = 'thinking {"a": 1}\n```json\n{"verdict": "pass", "issues": []}\n```\n'
    assert outputs.extract_json(text) == {"verdict": "pass", "issues": []}
    assert outputs.extract_json('done. {"verdict": "fail", "issues": ["x"]}') == {
        "verdict": "fail",
        "issues": ["x"],
    }
    assert outputs.extract_json("no json") is None


def test_problems() -> None:
    assert outputs.problems(SCHEMA, {"verdict": "pass", "issues": ["a"]}) == []
    found = outputs.problems(SCHEMA, {"verdict": "maybe", "issues": [1]})
    assert any("verdict" in p for p in found) and any("string items" in p for p in found)
    assert outputs.problems(SCHEMA, None) == ["no JSON object found in the reply"]
    assert "missing field 'issues'" in outputs.problems(SCHEMA, {"verdict": "pass"})
    assert "verdict" in outputs.instructions(SCHEMA) and "array of string" in outputs.instructions(
        SCHEMA
    )


# --- agents, models and efforts chosen by inputs ---------------------------------

ROLES = """
version: 1
name: roles
inputs:
  who: {type: string}
  size: {type: string, required: false}
defaults: {agent: "{{ inputs.who }}"}
nodes:
  a: {type: agent, task: do a, model: "{{ inputs.size }}"}
edges:
  - {from: start, to: a}
  - {from: a, to: end}
"""


def test_input_references_must_name_declared_inputs() -> None:
    with pytest.raises(UserError, match="refers to an input the workflow does not declare"):
        parse_workflow(ROLES.replace("inputs.who", "inputs.nobody"), "t.yaml")


def test_resolve_fills_agents_and_models_from_inputs() -> None:
    from src.engine.spec import AgentNode, resolve_workflow

    workflow = resolve_workflow(parse_workflow(ROLES, "t.yaml"), {"who": "alpha", "size": "m-2"})
    node = workflow.nodes["a"]
    assert workflow.defaults.agent == "alpha"
    assert isinstance(node, AgentNode) and node.model == "m-2"


@pytest.mark.parametrize(
    ("inputs", "message"),
    [
        ({"size": "m"}, 'comes from input "who"'),
        ({"who": "Not An Agent"}, "not a valid agent name"),
        ({"who": "alpha", "size": "--evil"}, "not a valid model name"),
    ],
)
def test_resolve_rejects_missing_or_bad_values(inputs: dict[str, str], message: str) -> None:
    from src.engine.spec import resolve_workflow

    with pytest.raises(UserError, match=message):
        resolve_workflow(parse_workflow(ROLES, "t.yaml"), inputs)


# Problems that name their node or edge (used by the workflow maker)

LOCATED = """
version: 1
name: located
inputs: {who: string}
defaults: {model: "{{ inputs.nobody }}"}
nodes:
  a: {type: agent, task: do a, agent: alpha, session: s, output_schema: {v: {kind: x}}}
  b: {type: agent, task: do b, agent: beta, session: s}
  c: {type: agent, task: do c, wait: all}
  lost: {type: shell, run: "true"}
edges:
  - {from: start, to: a}
  - {from: a, to: b}
  - {from: b, to: a}
  - {from: b, to: c}
"""


def _located(text: str) -> dict[str, Problem]:
    return {p.message: p for p in workflow_problems(yaml.safe_load(text))}


def test_each_graph_problem_names_its_nodes_and_edges() -> None:
    problems = _located(LOCATED)
    assert problems["node 'lost' cannot be reached from start"].nodes == ("lost",)
    assert problems["end cannot be reached from start"].nodes == ("end",)
    cycle = next(p for m, p in problems.items() if m.startswith("cycle"))
    assert cycle.nodes == ("a", "b")
    assert cycle.edges == (1, 2)
    unknown_input = problems["{{ inputs.nobody }} refers to an input the workflow does not declare"]
    assert unknown_input.nodes == ()
    assert problems["node 'a' output 'v': unknown keyword 'kind'"].nodes == ("a",)
    assert problems["node 'c' has no agent (set agent, or defaults.agent)"].nodes == ("c",)
    assert problems["node 'c' waits for all inputs but has fewer than two"].nodes == ("c",)
    assert problems["session 's' is shared by different agents: alpha, beta"].nodes == ("a", "b")


def test_edge_problems_name_their_edge() -> None:
    text = BASE.replace("to: b}", "to: ghost}").replace(
        "- {from: b, to: end}", "- {from: b, to: end, loop: {max: 2, on_max: nowhere}}"
    )
    problems = list(_located(text).values())
    assert [p.edges for p in problems] == [(1,), (2,)]
    assert all(p.nodes == () for p in problems)


def test_schema_problems_name_their_node_or_edge() -> None:
    text = BASE.replace("task: do a", 'task: ""').replace(
        "- {from: a, to: b}", "- {from: a, to: b, extra: 1}"
    )
    problems = list(_located(text).values())
    assert [(p.nodes, p.edges) for p in problems] == [(("a",), ()), ((), (1,))]
    assert problems[0].message == "nodes.a.agent.task: String should have at least 1 character"


def test_problems_match_parse_workflow_text() -> None:
    with pytest.raises(UserError) as caught:
        parse_workflow(LOCATED, "t.yaml")
    lines = [line.strip() for line in str(caught.value).splitlines()[1:]]
    assert lines == [p.message for p in workflow_problems(yaml.safe_load(LOCATED))]


def test_not_a_mapping_is_one_problem() -> None:
    assert [p.message for p in workflow_problems(["a"])] == ["a workflow must be a YAML mapping"]
