"""Execute a workflow graph.

The engine schedules nodes, evaluates edges, bounds loops, forks parallel
branches into their own worktrees and merges them at joins.

The state is checkpointed after every node, so a run interrupted by Ctrl+C, a
crash, a failure or a waiting human node can be resumed.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, Protocol

from src.adapters.base import (
    AdapterRegistry,
    AgentEvent,
    PermissionLevel,
    SessionHandle,
    SessionOptions,
)
from src.config.settings import HarnessSettings, RunSettings, parse_settings
from src.discovery.service import AgentStatus
from src.engine import outputs
from src.engine.expressions import ExpressionError, build_names, evaluate, render
from src.engine.shell import run_shell
from src.engine.spec import END, START, AgentNode, EdgeSpec, HumanNode, ShellNode, Workflow
from src.engine.state import MAIN_LANE, Activation, EngineState, Lane
from src.harness.agent_turn import TurnOutcome, run_turn
from src.harness.run_folder import RunFolder
from src.store.store import Store
from src.utils.clock import utc_now
from src.workspace.git import GitError
from src.workspace.manager import Workspace

EngineStatus = Literal["succeeded", "failed", "cancelled", "waiting"]
NodeStatus = Literal["succeeded", "failed", "cancelled", "waiting"]
Emit = Callable[[str | None, AgentEvent | dict[str, Any]], None]

_LEVELS = list(PermissionLevel)


@dataclass(frozen=True, slots=True)
class HumanAnswer:
    """What you answered at a human node."""

    approved: bool
    comment: str = ""


class HumanIO(Protocol):
    """How the engine asks you things. ``None`` means nobody can answer right now."""

    async def ask(self, node_id: str, prompt: str) -> HumanAnswer | None:
        """Ask an approve/reject question with an optional comment."""
        ...

    async def confirm(self, question: str) -> bool | None:
        """Ask a yes/no question."""
        ...


@dataclass(frozen=True, slots=True)
class NodeResult:
    """How one activation of a node ended."""

    status: NodeStatus
    data: dict[str, Any]
    error: str | None = None
    node_run_id: int | None = None


@dataclass(frozen=True, slots=True)
class EngineResult:
    """How the engine stopped."""

    status: EngineStatus
    error: str | None = None


@dataclass(frozen=True, slots=True)
class EngineContext:
    """Everything a run needs from the outside."""

    run_id: str
    workflow: Workflow
    inputs: Mapping[str, Any]
    folder: RunFolder
    store: Store
    registry: AdapterRegistry
    statuses: Mapping[str, AgentStatus]
    settings: RunSettings
    kill_grace: float
    workspace: Workspace
    repo: Path
    branch: str
    base: str
    human: HumanIO
    emit: Emit
    env: Mapping[str, str]
    harness: HarnessSettings | None = None


class _Fatal(Exception):
    """Stops the run with an error."""


class Engine:
    """Runs one workflow to completion, failure, cancellation or a waiting human node."""

    def __init__(self, ctx: EngineContext, state: EngineState) -> None:
        self.ctx = ctx
        self._limits = ctx.harness or parse_settings("", "defaults").harness
        self.state = state
        self._abort = asyncio.Event()
        self._started_at = asyncio.get_running_loop().time()
        self._elapsed = state.elapsed
        self._fatal: str | None = None
        self._running: dict[asyncio.Task[NodeResult], Activation] = {}

    # ----------------------------------------------------------------- helpers

    def _log(self, node: str | None, record: dict[str, Any]) -> None:
        self.ctx.folder.log_event(node, record)
        self.ctx.emit(node, record)

    def _save(self) -> None:
        self.state.elapsed = self._elapsed + asyncio.get_running_loop().time() - self._started_at
        self.ctx.store.runs.save_state(
            self.ctx.run_id, self.state.to_dict(list(self._running.values()))
        )

    def _names(self) -> dict[str, Any]:
        run = {
            "id": self.ctx.run_id,
            "branch": self.ctx.branch,
            "base": self.ctx.base,
            "workflow": self.ctx.workflow.name,
        }
        return build_names(self.ctx.inputs, run, list(self.ctx.workflow.nodes), self.state.results)

    def _lane_path(self, lane: str) -> Path:
        return Path(self.state.lanes[lane].path)

    # --------------------------------------------------------------- main loop

    async def run(self, stop: asyncio.Event) -> EngineResult:
        """Execute until nothing is left to do. ``stop`` cancels cleanly (state is kept)."""
        stop_waiter = asyncio.create_task(stop.wait())
        remaining = self._limits.max_runtime - self._elapsed
        deadline = asyncio.create_task(asyncio.sleep(max(0, remaining)))
        try:
            if not self.state.started:
                self.state.started = True
                await self._fire(START, "succeeded", MAIN_LANE)
            self._save()
            while not self._abort.is_set():
                if remaining <= 0 or deadline.done():
                    raise _Fatal("workflow time budget exhausted. Review harness.max_runtime")
                self._start_ready()
                if not self._running:
                    break
                done, _ = await asyncio.wait(
                    {*self._running, stop_waiter, deadline}, return_when=asyncio.FIRST_COMPLETED
                )
                if deadline in done:
                    raise _Fatal("workflow time budget exhausted. Review harness.max_runtime")
                if stop_waiter in done:
                    self._abort.set()
                for task, activation in list(self._running.items()):
                    if task in done:
                        del self._running[task]
                        await self._complete(activation, task.result())
                self._save()
        except _Fatal as error:
            self._fatal = str(error)
            self._abort.set()
        finally:
            deadline.cancel()
            stop_waiter.cancel()
            await self._drain()
        if stop.is_set() and self._fatal is None:
            return EngineResult("cancelled", "cancelled")
        if self._fatal is not None:
            return EngineResult("failed", self._fatal)
        if self.state.waiting:
            return EngineResult("waiting")
        if self.state.end_reached:
            return EngineResult("succeeded")
        last = next(reversed(self.state.results), None) if self.state.results else None
        detail = f" after node {last!r}" if last else ""
        return EngineResult(
            "failed", f"the run stopped{detail}: no edge led anywhere, end was not reached"
        )

    async def _drain(self) -> None:
        """Wait for running nodes to stop (they see the abort) and put them back in the queue."""
        if not self._running:
            self._save()
            return
        self._abort.set()
        for task, activation in self._running.items():
            if isinstance(self.ctx.workflow.nodes[activation.node], HumanNode):
                task.cancel()
        results = await asyncio.gather(*self._running, return_exceptions=True)
        for activation, result in zip(list(self._running.values()), results, strict=True):
            if isinstance(result, NodeResult) and result.status == "succeeded":
                with contextlib.suppress(_Fatal, GitError):
                    await self._complete(activation, result)
            else:
                self.state.queue.insert(0, activation)
        self._running.clear()
        self._save()

    def _start_ready(self) -> None:
        busy = {a.node for a in self._running.values()}
        for activation in list(self.state.queue):
            if len(self._running) >= self.ctx.settings.max_parallel:
                return
            if activation.node in busy:
                continue
            if self.state.node_starts >= self._limits.max_node_starts:
                raise _Fatal(
                    "workflow node budget exhausted; raise harness.max_node_starts to resume"
                )
            self.state.node_starts += 1
            self.state.queue.remove(activation)
            busy.add(activation.node)
            task = asyncio.create_task(self._run_node(activation))
            self._running[task] = activation
            self._save()

    # ------------------------------------------------------------------ edges

    async def _complete(self, activation: Activation, result: NodeResult) -> None:
        node = activation.node
        if result.status == "cancelled":
            self.state.queue.insert(0, activation)
            return
        if result.status == "waiting":
            self.state.waiting.append(activation)
            return
        self.state.rounds[node] = self.state.rounds.get(node, 0) + 1
        self.state.results[node] = result.data
        if not isinstance(self.ctx.workflow.nodes[node], HumanNode):
            await self._commit(activation, result)
        self._log(node, {"type": "node_finished", "status": result.status, "error": result.error})
        await self._fire(node, result.status, activation.lane, activation, result.error)

    async def _commit(self, activation: Activation, result: NodeResult) -> None:
        round_ = self.state.rounds[activation.node]
        message = f"openagent {self.ctx.run_id}: {activation.node} (round {round_})"
        sha = await self.ctx.workspace.commit_all(self._lane_path(activation.lane), message)
        if sha and result.node_run_id is not None:
            self.ctx.store.node_runs.set_commit(result.node_run_id, sha)
        if sha:
            self._log(
                activation.node, {"type": "committed", "commit": sha, "lane": activation.lane}
            )

    def _edge_fires(self, edge: EdgeSpec, status: str) -> bool:
        if status != "succeeded" and edge.when is None:
            return False
        if edge.when is None:
            return True
        try:
            return evaluate(edge.when, self._names())
        except ExpressionError as error:
            raise _Fatal(str(error)) from error

    async def _fire(
        self,
        node: str,
        status: str,
        lane: str,
        activation: Activation | None = None,
        error: str | None = None,
    ) -> None:
        fired = [(i, e) for i, e in self.ctx.workflow.outgoing(node) if self._edge_fires(e, status)]
        if status != "succeeded" and not fired:
            if activation is not None:
                self.state.failed.append(activation)
            raise _Fatal(f"node {node!r} failed: {error}")
        forward = [pair for pair in fired if pair[1].loop is None]
        for index, edge in fired:
            self._log(node, {"type": "edge", "from": edge.from_, "to": edge.to, "when": edge.when})
            if edge.loop is not None:
                await self._loop_edge(index, edge, lane)
                continue
            target_lane = lane
            if len(forward) > 1 and edge.to != END:
                target_lane = await self._fork(lane, edge.to)
            await self._activate(edge.to, target_lane, index)

    async def _loop_edge(self, index: int, edge: EdgeSpec, lane: str) -> None:
        loop = edge.loop
        assert loop is not None  # noqa: S101 - callers check
        count = self.state.loop_counts.get(str(index), 0) + 1
        if count <= loop.max:
            self.state.loop_counts[str(index)] = count
            await self._activate(edge.to, lane, index, loop=True)
            return
        self._log(
            edge.from_,
            {
                "type": "loop_limit",
                "edge": f"{edge.from_}->{edge.to}",
                "max": loop.max,
                "on_max": loop.on_max,
            },
        )
        if loop.on_max == "fail":
            raise _Fatal(f"loop {edge.from_} -> {edge.to} reached its max of {loop.max}")
        if loop.on_max != "continue":
            await self._activate(loop.on_max, lane, None, loop=True)

    async def _activate(
        self, target: str, lane: str, via: int | None, *, loop: bool = False
    ) -> None:
        if target == END:
            self.state.end_reached = True
            return
        node = self.ctx.workflow.nodes[target]
        if node.wait == "all" and not loop and via is not None:
            arrivals = self.state.arrivals.setdefault(target, [])
            arrivals.append((via, lane))
            needed = set(self.ctx.workflow.incoming_forward(target))
            if not needed <= {i for i, _ in arrivals}:
                return
            lanes = list(dict.fromkeys(name for _, name in arrivals))
            self.state.arrivals[target] = []
            lane = await self._join(target, lanes)
        self.state.queue.append(Activation(target, lane, via))

    # ------------------------------------------------------------------ lanes

    async def _fork(self, parent: str, target: str) -> str:
        name = target
        suffix = 1
        while name in self.state.lanes:
            suffix += 1
            name = f"{target}-{suffix}"
        branch = f"{self.ctx.branch}--{name}"
        path = self.ctx.folder.lane_path(name)
        start = await self.ctx.workspace.head(self._lane_path(parent))
        await self.ctx.workspace.create_worktree(self.ctx.repo, branch, path, start)
        self.state.lanes[name] = Lane(name, branch, str(path), parent)
        self._log(None, {"type": "lane_created", "lane": name, "branch": branch, "from": parent})
        return name

    async def _join(self, node: str, lanes: list[str]) -> str:
        if len(lanes) == 1:
            return lanes[0]
        first = self.state.lanes[lanes[0]]
        target = first.parent or first.name
        for name in lanes:
            if name == target:
                continue
            lane = self.state.lanes[name]
            message = f"openagent {self.ctx.run_id}: join {name} into {target} for {node}"
            merged = await self.ctx.workspace.merge_branch(
                self._lane_path(target), lane.branch, message
            )
            if not merged.ok:
                raise _Fatal(
                    f"merge conflict joining branch {name!r} into {target!r} "
                    f"before {node!r}: {merged.detail}"
                )
            await self.ctx.workspace.remove_worktree(self.ctx.repo, Path(lane.path))
            self.state.lanes[name] = replace(lane, merged=True)
            self._log(node, {"type": "lanes_merged", "from": name, "into": target})
        return target

    # ------------------------------------------------------------------ nodes

    async def _run_node(self, activation: Activation) -> NodeResult:
        node = self.ctx.workflow.nodes[activation.node]
        try:
            if isinstance(node, AgentNode):
                return await self._agent(activation, node)
            if isinstance(node, ShellNode):
                return await self._shell(activation, node)
            return await self._human(activation, node)
        except ExpressionError as error:
            return NodeResult("failed", {"status": "failed"}, str(error))

    def _retries(self, node: AgentNode | ShellNode) -> int:
        defaults = self.ctx.workflow.defaults
        if node.retries is not None:
            return node.retries
        return defaults.retries if defaults.retries is not None else self.ctx.settings.retries

    def _timeout(self, node: AgentNode | ShellNode) -> float:
        return node.timeout or self.ctx.workflow.defaults.timeout or self.ctx.settings.node_timeout

    def _start_row(self, activation: Activation, attempt: int, **agent: Any) -> int:
        return self.ctx.store.node_runs.start(
            self.ctx.run_id,
            activation.node,
            agent=agent.get("agent"),
            model=agent.get("model"),
            effort=agent.get("effort"),
            permissions=agent.get("permissions"),
            session_id=agent.get("session_id"),
            started_at=utc_now(),
            attempt=attempt,
            loop_round=self.state.rounds.get(activation.node, 0),
            lane=activation.lane,
        )

    async def _shell(self, activation: Activation, node: ShellNode) -> NodeResult:
        command = render(node.run, self._names())
        round_ = self.state.rounds.get(activation.node, 0)
        env = {
            **self.ctx.env,
            "OPENAGENT_RUN_ID": self.ctx.run_id,
            "OPENAGENT_NODE": activation.node,
        }
        attempt = 0
        while True:
            attempt += 1
            row = self._start_row(activation, attempt)
            self._log(
                activation.node,
                {
                    "type": "node_started",
                    "kind": "shell",
                    "command": command,
                    "round": round_,
                    "attempt": attempt,
                },
            )
            prefix = f"r{round_}-a{attempt}"
            result = await run_shell(
                self.ctx.settings.shell,
                command,
                cwd=self._lane_path(activation.lane),
                env=env,
                timeout=self._timeout(node),
                stop=self._abort,
                kill_grace=self.ctx.kill_grace,
                artifacts=self.ctx.folder.artifacts_dir(activation.node) / prefix,
                capture_bytes=self.ctx.settings.capture_bytes,
            )
            data = {
                "status": "succeeded" if result.exit_code == 0 else "failed",
                "exit_code": result.exit_code,
                "stdout": result.stdout,
                "stderr": result.stderr,
                "round": round_,
            }
            if result.cancelled:
                status, error = "cancelled", "cancelled"
            elif result.timed_out:
                status, error = "failed", f"timed out after {self._timeout(node):g}s"
            elif result.spawn_error:
                status, error = "failed", f"could not start: {result.spawn_error}"
            elif result.exit_code != 0:
                status, error = "failed", f"exit code {result.exit_code}"
            else:
                status, error = "succeeded", None
            data["status"] = status
            self.ctx.store.node_runs.finish(row, status, utc_now(), output=data, error=error)  # type: ignore[arg-type]
            if status == "failed" and attempt <= self._retries(node) and not self._abort.is_set():
                continue
            return NodeResult(status, data, error, row)  # type: ignore[arg-type]

    async def _human(self, activation: Activation, node: HumanNode) -> NodeResult:
        prompt = render(node.prompt, self._names())
        self._log(activation.node, {"type": "human_question", "prompt": prompt})
        answer = await self.ctx.human.ask(activation.node, prompt)
        if answer is None:
            self._log(activation.node, {"type": "waiting", "prompt": prompt})
            return NodeResult("waiting", {})
        row = self._start_row(activation, 1)
        data = {
            "status": "succeeded",
            "approved": answer.approved,
            "comment": answer.comment,
            "round": self.state.rounds.get(activation.node, 0),
        }
        self.ctx.store.node_runs.finish(row, "succeeded", utc_now(), output=data)
        self._log(
            activation.node,
            {"type": "human_answer", "approved": answer.approved, "comment": answer.comment},
        )
        return NodeResult("succeeded", data, None, row)

    async def _session(
        self, activation: Activation, node: AgentNode, agent_id: str, options: SessionOptions
    ) -> tuple[SessionHandle, str]:
        adapter = self.ctx.registry[agent_id]
        round_ = self.state.rounds.get(activation.node, 0)
        name = node.session or f"{activation.node}-r{round_}"
        if activation.lane != MAIN_LANE:
            name = f"{activation.lane}:{name}"
        options = replace(options, label=f"openagent {self.ctx.run_id} {name}")
        row = self.ctx.store.sessions.find(self.ctx.run_id, name)
        if row is not None:
            # With openagent's memory the history travels with each prompt, so
            # the agent's own session is never resumed.
            if self._limits.memory == "agent" and row.agent_session_id:
                return await adapter.resume(row.agent_session_id, options), row.id
            return await adapter.start_session(options), row.id
        handle = await adapter.start_session(options)
        row_id = f"{self.ctx.run_id}:{name}"
        self.ctx.store.sessions.create(
            row_id, self.ctx.run_id, name, agent_id, handle.agent_session_id, utc_now()
        )
        return handle, row_id

    async def _agent(self, activation: Activation, node: AgentNode) -> NodeResult:
        defaults = self.ctx.workflow.defaults
        agent_id = node.agent or defaults.agent
        if agent_id is None:  # rejected by validation
            return NodeResult("failed", {"status": "failed"}, "no agent")
        status = self.ctx.statuses[agent_id]
        model = node.model or defaults.model
        effort = node.effort or defaults.effort
        level = node.permissions or defaults.permissions or self.ctx.settings.permissions
        round_ = self.state.rounds.get(activation.node, 0)
        prompt = render(node.task, self._names())
        if node.output_schema:
            prompt += outputs.instructions(node.output_schema)
        retries = self._retries(node)
        attempt = 0
        failures = 0
        while True:
            attempt += 1
            options = SessionOptions(
                self._lane_path(activation.lane),
                level,
                model,
                effort,
                confirm=self.ctx.human.confirm,
                confirm_kinds=self._limits.confirm.kinds(level),
                tools=node.tools,
                tool_capture_chars=self._limits.capture_chars,
            )
            try:
                handle, session_row = await self._session(activation, node, agent_id, options)
            except ValueError as error:
                return NodeResult("failed", {"status": "failed"}, str(error))
            row = self._start_row(
                activation,
                attempt,
                agent=agent_id,
                model=model,
                effort=effort,
                permissions=level,
                session_id=session_row,
            )
            self._log(
                activation.node,
                {
                    "type": "node_started",
                    "kind": "agent",
                    "agent": agent_id,
                    "model": model,
                    "effort": effort,
                    "permissions": level.value,
                    "round": round_,
                    "attempt": attempt,
                },
            )
            outcome = await self._turn(
                activation,
                handle,
                session_row,
                prompt,
                f"{activation.node}-r{round_}-a{attempt}",
                node,
            )
            data: dict[str, Any] = {
                "status": outcome.status,
                "output": outcome.output,
                "agent": agent_id,
                "round": round_,
                "denied": list(outcome.denied),
            }
            problem = outcome.error
            final = outcome.status
            if final == "succeeded" and node.output_schema:
                final, problem, fields = await self._structured(
                    activation,
                    handle,
                    session_row,
                    node,
                    outcome,
                    self._limits.memory == "openagent"
                    or (status.capabilities is not None and status.capabilities.session_resume),
                )
                data.update(fields)
            if final == "succeeded":
                final, problem = self._collect_produces(activation, node)
            if final == "succeeded" and node.verify:
                final, problem = await self._verify(activation, node, attempt)
            data["status"] = final
            self.ctx.store.node_runs.finish(
                row, final, utc_now(), output=data, usage=outcome.usage, error=problem
            )
            self.ctx.store.sessions.touch(session_row, utc_now())
            if outcome.output:
                self.ctx.folder.write_artifact(
                    activation.node, f"r{round_}-a{attempt}/result.md", outcome.output
                )
            if outcome.limited:
                return NodeResult(final, data, problem, row)
            if (
                outcome.denied
                and node.escalate
                and level is not PermissionLevel.FULL
                and final != "cancelled"
            ):
                higher = _LEVELS[_LEVELS.index(level) + 1]
                question = (
                    f"Node {activation.node!r} was refused: {', '.join(outcome.denied)}. "
                    f"Re-run it with permissions={higher.value}?"
                )
                self._log(
                    activation.node,
                    {
                        "type": "escalation_asked",
                        "to": higher.value,
                        "denied": list(outcome.denied),
                    },
                )
                if await self.ctx.human.confirm(question):
                    level = higher
                    continue
            if final == "failed" and failures < retries and not self._abort.is_set():
                failures += 1
                continue
            return NodeResult(final, data, problem, row)

    async def _verify(
        self, activation: Activation, node: AgentNode, attempt: int
    ) -> tuple[Literal["succeeded", "failed", "cancelled"], str | None]:
        """Run explicitly configured checks, retaining evidence before finishing."""
        round_ = self.state.rounds.get(activation.node, 0)
        for index, command in enumerate(node.verify):
            prefix = f"r{round_}-a{attempt}/verify-{index}"
            result = await run_shell(
                self.ctx.settings.shell,
                render(command, self._names()),
                cwd=self._lane_path(activation.lane),
                env=self.ctx.env,
                timeout=self._timeout(node),
                stop=self._abort,
                kill_grace=self.ctx.kill_grace,
                artifacts=self.ctx.folder.artifacts_dir(activation.node) / prefix,
                capture_bytes=self.ctx.settings.capture_bytes,
            )
            self._log(
                activation.node,
                {
                    "type": "verification",
                    "command": command,
                    "exit_code": result.exit_code,
                    "artifact": prefix,
                },
            )
            if result.cancelled:
                return "cancelled", "verification cancelled"
            if result.exit_code != 0:
                return "failed", f"verification failed: {command}; inspect {prefix} artifacts"
        return "succeeded", None

    async def _turn(
        self,
        activation: Activation,
        handle: SessionHandle,
        session_row: str,
        prompt: str,
        raw_name: str,
        node: AgentNode,
    ) -> TurnOutcome:
        return await run_turn(
            self.ctx.registry[handle.agent_id],
            handle,
            prompt,
            store=self.ctx.store,
            session_row_id=session_row,
            folder=self.ctx.folder,
            node_id=activation.node,
            raw_name=raw_name,
            timeout=self._timeout(node),
            limits=self._limits,
            on_event=lambda event: self.ctx.emit(activation.node, event),
            stop=self._abort,
        )

    async def _structured(
        self,
        activation: Activation,
        handle: SessionHandle,
        session_row: str,
        node: AgentNode,
        outcome: TurnOutcome,
        can_resume: bool,
    ) -> tuple[Literal["succeeded", "failed", "cancelled"], str | None, dict[str, Any]]:
        schema = node.output_schema or {}
        data = outputs.extract_json(outcome.output or "")
        issues = outputs.problems(schema, data)
        tries = self.ctx.settings.structured_output_retries if can_resume else 0
        fix = 0
        while issues and fix < tries and not self._abort.is_set():
            fix += 1
            self._log(activation.node, {"type": "output_retry", "problems": issues})
            retry = await self._turn(
                activation,
                handle,
                session_row,
                outputs.retry_prompt(schema, issues),
                f"{activation.node}-fix{fix}",
                node,
            )
            if retry.status != "succeeded":
                return retry.status, retry.error, {}
            data = outputs.extract_json(retry.output or "")
            issues = outputs.problems(schema, data)
        if issues or data is None:
            return "failed", "output did not match output_schema: " + "; ".join(issues), {}
        return "succeeded", None, {k: data[k] for k in schema}

    def _collect_produces(
        self, activation: Activation, node: AgentNode
    ) -> tuple[Literal["succeeded", "failed"], str | None]:
        root = self._lane_path(activation.lane)
        missing = []
        for relative in node.produces:
            path = (root / relative).resolve()
            if not path.is_relative_to(root.resolve()) or not path.is_file():
                missing.append(relative)
                continue
            self.ctx.folder.copy_artifact(activation.node, path, relative)
        if missing:
            return "failed", f"did not produce: {', '.join(missing)}"
        return "succeeded", None
