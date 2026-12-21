"""The workflow maker without a window: build a workflow from nothing, save it, use it."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from src.cli import app
from src.cli.context import AppContext, build_context
from src.gui.document import WorkflowDocument
from src.gui.layout import place_missing
from src.gui.positions import PositionStore
from src.utils.files import write_atomic
from tests.fakes import FakeAdapter

runner = CliRunner()


@pytest.fixture
def context(tmp_path: Path) -> Iterator[AppContext]:
    env = {
        "OPENAGENT_CONFIG_DIR": str(tmp_path / "config"),
        "OPENAGENT_DATA_DIR": str(tmp_path / "data"),
    }
    ctx = build_context(env, registry={"fake": FakeAdapter("fake")})
    yield ctx
    ctx.close()


def _build_plan_code_test() -> WorkflowDocument:
    doc = WorkflowDocument.new("my-flow")
    doc.set_workflow_field("inputs", {"task": "string"})
    doc.set_workflow_field("defaults", {"agent": "fake"})
    for node_id, kind in (("plan", "agent"), ("code", "agent"), ("test", "shell")):
        doc.add_node(kind, node_id)
    doc.set_node_field("plan", "task", "Plan: {{ inputs.task }}")
    doc.set_node_field("plan", "permissions", "read")
    doc.set_node_field("code", "task", "Follow the plan:\n{{ plan.output }}\n")
    doc.set_node_field("test", "run", "pytest -q")
    doc.connect("start", "plan")
    doc.connect("plan", "code")
    doc.connect("code", "test")
    doc.connect("test", "end", when="test.exit_code == 0")
    assert doc.closes_cycle("test", "code")
    doc.connect("test", "code", when="test.exit_code != 0", loop_max=3)
    return doc


def test_build_save_and_validate(context: AppContext) -> None:
    doc = _build_plan_code_test()
    assert doc.problems() == []

    target = context.paths.workflows_dir / "my-flow.yaml"
    target.parent.mkdir(parents=True)
    write_atomic(target, doc.to_yaml())
    store = PositionStore(context.paths.layouts_dir)
    edges = [(str(e["from"]), str(e["to"]), bool(e.get("loop"))) for e in doc.edges]
    store.save(target, place_missing(doc.positions, doc.node_ids, edges))
    doc.mark_saved()

    result = runner.invoke(app, ["validate", "my-flow"], obj=context)
    assert result.exit_code == 0, result.output
    assert "my-flow: valid" in result.output

    reopened = WorkflowDocument.from_yaml(target.read_text(encoding="utf-8"), str(target))
    assert reopened.data == doc.data
    assert set(store.load(target)) == {"start", "plan", "code", "test", "end"}


def test_a_broken_workflow_shows_the_same_problems_as_validate(context: AppContext) -> None:
    doc = _build_plan_code_test()
    doc.add_node("agent", "review")
    doc.set_node_field("plan", "task", None)
    target = context.paths.workflows_dir / "broken.yaml"
    target.parent.mkdir(parents=True)
    target.write_text(doc.to_yaml(), encoding="utf-8")

    result = runner.invoke(app, ["validate", str(target)], obj=context)
    assert result.exit_code == 2
    shown = [p.message for p in doc.problems()]
    assert shown == [
        "nodes.plan.agent.task: Field required",
        "nodes.review.agent.task: Field required",
    ]
    printed = "".join(result.output.split())
    for message in shown:
        assert "".join(message.split()) in printed


def test_undo_everything_back_to_an_empty_workflow() -> None:
    doc = _build_plan_code_test()
    while doc.undo():
        pass
    assert doc.data == WorkflowDocument.new("my-flow").data
