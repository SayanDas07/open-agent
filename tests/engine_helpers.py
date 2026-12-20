"""Helpers for workflow tests: scripted agents and people, and shared workflows."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from src.adapters.base import (
    AgentEvent,
    DoneEvent,
    SessionHandle,
    TextEvent,
)
from src.config.paths import Paths
from src.config.settings import Settings
from src.discovery.service import DiscoveryService
from src.engine.runner import HumanAnswer
from src.engine.service import RunOutcome, RunService
from src.store.store import Store
from src.workspace.manager import Workspace
from tests.fakes import FakeAdapter

Script = Callable[[str, SessionHandle], Sequence[AgentEvent]]


def done(text: str) -> list[AgentEvent]:
    return [TextEvent(text), DoneEvent("end_turn", text)]


def writes(name: str, content: str = "x\n", reply: str = "ok") -> Script:
    def script(_text: str, session: SessionHandle) -> list[AgentEvent]:
        (session.options.cwd / name).write_text(content)
        return done(reply)

    return script


class Human:
    """Scripted answers; ``None`` means nobody is there."""

    def __init__(
        self, answers: Sequence[HumanAnswer | None] = (), confirms: Sequence[bool | None] = ()
    ) -> None:
        self.answers = list(answers)
        self.confirms = list(confirms)
        self.asked: list[str] = []

    async def ask(self, node_id: str, prompt: str) -> HumanAnswer | None:
        self.asked.append(prompt)
        return self.answers.pop(0) if self.answers else None

    async def confirm(self, question: str) -> bool | None:
        self.asked.append(question)
        return self.confirms.pop(0) if self.confirms else None


class Env:
    def __init__(self, tmp_path: Path, store: Store, settings: Settings, repo: Path) -> None:
        self.tmp_path = tmp_path
        self.store = store
        self.settings = settings
        self.repo = repo
        self.paths = Paths(config_dir=tmp_path / "cfg", data_dir=tmp_path / "data")
        self.events: list[tuple[str | None, Any]] = []
        self.warnings: list[str] = []

    def service(self, *adapters: FakeAdapter) -> RunService:
        registry = {a.id: a for a in adapters}
        workspace = Workspace(self.paths.locks_dir, 10.0, "openagent", "openagent@localhost")
        discovery = DiscoveryService(registry, self.store, self.settings)
        return RunService(
            registry,
            discovery,
            self.store,
            self.paths,
            self.settings,
            workspace,
            {"PATH": "/usr/bin:/bin"},
        )

    def write(self, text: str) -> Path:
        path = self.tmp_path / "wf.yaml"
        path.write_text(text)
        return path

    async def run(
        self,
        service: RunService,
        text: str,
        inputs: dict[str, str] | None = None,
        human: Human | None = None,
        stop: asyncio.Event | None = None,
    ) -> RunOutcome:
        prepared = await service.prepare(
            self.write(text), inputs or {}, self.repo, self.warnings.append
        )
        return await service.start(
            prepared,
            human=human or Human(),
            emit=lambda node, event: self.events.append((node, event)),
            stop=stop or asyncio.Event(),
        )

    def node_statuses(self, run_id: str) -> list[tuple[str, int, int, str]]:
        return [
            (n.node_id, n.loop_round, n.attempt, n.status)
            for n in self.store.node_runs.list_by_run(run_id)
        ]


LINEAR = """
version: 1
name: linear
inputs: {task: string}
defaults: {agent: alpha}
nodes:
  build: {type: agent, task: "Do: {{ inputs.task }}"}
  check: {type: shell, run: "test -f feature.txt && echo found-it"}
edges:
  - {from: start, to: build}
  - {from: build, to: check}
  - {from: check, to: end}
"""

LOOP = """
version: 1
name: loop
defaults: {agent: alpha}
nodes:
  build:
    type: agent
    session: builder
    task: "{% if test.exit_code %}fix: {{ test.stdout }}{% else %}build{% endif %}"
  test: {type: shell, run: "test -f done.txt || (echo not-yet; exit 1)"}
edges:
  - {from: start, to: build}
  - {from: build, to: test}
  - {from: test, to: build, when: "test.exit_code != 0", loop: {max: LIMIT, on_max: ON_MAX}}
  - {from: test, to: end, when: "test.exit_code == 0"}
"""


def builds_on(attempt: int) -> Script:
    calls = {"n": 0}

    def script(_text: str, session: SessionHandle) -> list[AgentEvent]:
        calls["n"] += 1
        if calls["n"] >= attempt:
            (session.options.cwd / "done.txt").write_text("done\n")
        return done(f"call {calls['n']}")

    return script


REVIEW = """
version: 1
name: review
defaults: {agent: alpha}
nodes:
  review:
    type: agent
    task: review
    output_schema:
      verdict: {enum: [pass, fail]}
  fixed: {type: shell, run: "echo fixing"}
edges:
  - {from: start, to: review}
  - {from: review, to: end, when: "review.verdict == 'pass'"}
  - {from: review, to: fixed, when: "review.verdict == 'fail'"}
  - {from: fixed, to: end}
"""


PARALLEL = """
version: 1
name: fan
defaults: {agent: alpha}
nodes:
  left: {type: agent, agent: alpha, task: left}
  right: {type: agent, agent: beta, task: right}
  join: {type: shell, wait: all, run: "cat left.txt right.txt"}
edges:
  - {from: start, to: left}
  - {from: start, to: right}
  - {from: left, to: join}
  - {from: right, to: join}
  - {from: join, to: end}
"""
