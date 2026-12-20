"""The CLI, with an injected context so no real agent runs."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
from typer.testing import CliRunner

from src.adapters.base import AgentEvent, ErrorEvent, SessionHandle
from src.cli import app
from src.cli.context import AppContext, build_context
from src.version import __version__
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


def test_help_lists_commands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in ("agents", "models", "exec"):
        assert command in result.output


def test_version_is_the_one_in_the_code() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.output.strip() == f"openagent {__version__}"


def test_agents_table(context: AppContext) -> None:
    result = runner.invoke(app, ["agents"], obj=context)
    assert result.exit_code == 0, result.output
    assert "fake" in result.output
    assert "ready" in result.output


def test_agents_json(context: AppContext) -> None:
    result = runner.invoke(app, ["agents", "--json"], obj=context)
    assert result.exit_code == 0
    (agent,) = json.loads(result.output)
    assert agent["id"] == "fake"
    assert agent["ready"] is True
    assert agent["efforts"] == ["low", "medium", "high", "turbo"]


def test_models_shows_agent_effort_levels(context: AppContext) -> None:
    result = runner.invoke(app, ["models", "fake"], obj=context)
    assert result.exit_code == 0
    assert "low, medium, high, turbo" in result.output
    assert "fake-small" in result.output


def test_models_unknown_agent_is_a_usage_error(context: AppContext) -> None:
    result = runner.invoke(app, ["models", "nope"], obj=context)
    assert result.exit_code == 2
    assert "unknown agent" in result.output


def test_exec_prints_answer_and_continue_hint(context: AppContext, tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["exec", "fake", "hi there", "-e", "turbo", "-C", str(tmp_path)], obj=context
    )
    assert result.exit_code == 0, result.output
    assert "echo: hi there" in result.output
    assert "--continue-session" in result.output


def test_exec_reads_prompt_from_stdin(context: AppContext, tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["exec", "fake", "-", "-C", str(tmp_path), "--json"], input="from stdin", obj=context
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["output"] == "echo: from stdin"


def test_exec_bad_effort_is_a_usage_error(context: AppContext, tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["exec", "fake", "hi", "-e", "ludicrous", "-C", str(tmp_path)], obj=context
    )
    assert result.exit_code == 2
    assert "choose one of: low, medium, high, turbo" in result.output


def test_exec_bad_timeout_is_a_usage_error(context: AppContext, tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["exec", "fake", "hi", "--timeout", "soon", "-C", str(tmp_path)], obj=context
    )
    assert result.exit_code == 2
    assert "invalid duration" in result.output


def test_exec_failure_exits_1(tmp_path: Path) -> None:
    def failing(_text: str, _s: SessionHandle) -> Sequence[AgentEvent]:
        return [ErrorEvent("boom")]

    env = {
        "OPENAGENT_CONFIG_DIR": str(tmp_path / "config"),
        "OPENAGENT_DATA_DIR": str(tmp_path / "data"),
    }
    ctx = build_context(env, registry={"fake": FakeAdapter(script=failing)})
    try:
        result = runner.invoke(app, ["exec", "fake", "hi", "-C", str(tmp_path)], obj=ctx)
    finally:
        ctx.close()
    assert result.exit_code == 1
    assert "boom" in result.output


def test_invalid_config_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.toml").write_text("[agents.nope]\n")
    monkeypatch.setenv("OPENAGENT_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("OPENAGENT_DATA_DIR", str(tmp_path / "data"))
    result = runner.invoke(app, ["agents"])
    assert result.exit_code == 2
    assert "unknown agent" in result.output


# --- workflow commands ----------------------------------------------------------

WORKFLOW = """
version: 1
name: tiny
description: A tiny workflow
inputs: {task: string}
nodes:
  build: {type: agent, agent: fake, task: "{{ inputs.task }}"}
  check: {type: shell, run: "echo checked"}
edges:
  - {from: start, to: build}
  - {from: build, to: check}
  - {from: check, to: end}
"""


@pytest.fixture
def workflow_file(tmp_path: Path) -> Path:
    path = tmp_path / "tiny.yaml"
    path.write_text(WORKFLOW)
    return path


def test_help_lists_workflow_commands() -> None:
    result = runner.invoke(app, ["--help"])
    for command in (
        "run",
        "resume",
        "cancel",
        "watch",
        "runs",
        "show",
        "logs",
        "graph",
        "validate",
        "workflows",
        "init",
        "merge",
        "discard",
    ):
        assert command in result.output


def test_workflows_lists_the_library(context: AppContext) -> None:
    result = runner.invoke(app, ["workflows"], obj=context)
    assert result.exit_code == 0
    assert "feature-build" in result.output and "library" in result.output


def test_validate_and_graph(context: AppContext, workflow_file: Path) -> None:
    result = runner.invoke(app, ["validate", str(workflow_file)], obj=context)
    assert result.exit_code == 0, result.output
    assert "tiny: valid" in result.output
    tree = runner.invoke(app, ["graph", str(workflow_file)], obj=context)
    assert "build" in tree.output and "check" in tree.output
    mermaid = runner.invoke(app, ["graph", str(workflow_file), "--mermaid"], obj=context)
    assert mermaid.output.startswith("flowchart TB") and "build --> check" in mermaid.output


def test_validate_reports_agent_problems(context: AppContext, workflow_file: Path) -> None:
    workflow_file.write_text(WORKFLOW.replace("agent: fake", "agent: ghost"))
    result = runner.invoke(app, ["validate", str(workflow_file)], obj=context)
    assert result.exit_code == 2
    assert 'unknown agent "ghost"' in result.output


def test_init_copies_a_template(context: AppContext) -> None:
    result = runner.invoke(app, ["init", "mine", "--from", "fix-tests"], obj=context)
    assert result.exit_code == 0, result.output
    created = context.paths.workflows_dir / "mine.yaml"
    assert "name: mine" in created.read_text()
    again = runner.invoke(app, ["init", "mine"], obj=context)
    assert again.exit_code == 2 and "already exists" in again.output


def test_run_show_logs_runs_and_discard(
    context: AppContext, workflow_file: Path, repo: Path
) -> None:
    result = runner.invoke(app, ["run", str(workflow_file), "do it", "-C", str(repo)], obj=context)
    assert result.exit_code == 0, result.output
    assert "succeeded" in result.output and "openagent merge" in result.output
    (run,) = context.store.runs.list(5)
    listing = runner.invoke(app, ["runs"], obj=context)
    assert run.id[:15] in listing.output
    show = runner.invoke(app, ["show", run.id], obj=context)
    assert "build" in show.output and "check" in show.output
    logs = runner.invoke(app, ["logs", run.id, "--node", "check"], obj=context)
    assert "[check]" in logs.output and "succeeded" in logs.output
    discard = runner.invoke(app, ["discard", run.id, "--yes"], obj=context)
    assert discard.exit_code == 0 and "removed" in discard.output


def test_run_json_and_missing_input(context: AppContext, workflow_file: Path, repo: Path) -> None:
    missing = runner.invoke(app, ["run", str(workflow_file), "-C", str(repo)], obj=context)
    assert missing.exit_code == 2 and 'missing input "task"' in missing.output
    result = runner.invoke(
        app, ["run", str(workflow_file), "-i", "task=x", "-C", str(repo), "--json"], obj=context
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["status"] == "succeeded"


def test_run_that_waits_exits_3(context: AppContext, tmp_path: Path, repo: Path) -> None:
    path = tmp_path / "ask.yaml"
    path.write_text(
        'version: 1\nname: ask\nnodes:\n  ok: {type: human, prompt: "sure?"}\n'
        "edges:\n  - {from: start, to: ok}\n  - {from: ok, to: end}\n"
    )
    result = runner.invoke(app, ["run", str(path), "-C", str(repo)], obj=context)
    assert result.exit_code == 3, result.output
    assert "waiting" in result.output and "openagent resume" in result.output
