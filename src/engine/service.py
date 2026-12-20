"""Workflow runs: preflight, start, resume, cancel, merge and discard."""

from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

from src.adapters.base import AdapterRegistry
from src.config.paths import Paths
from src.config.settings import Settings
from src.discovery.service import AgentStatus, DiscoveryService
from src.engine.runner import Emit, Engine, EngineContext, EngineResult, EngineStatus, HumanIO
from src.engine.spec import (
    AgentNode,
    InputSpec,
    LoadedWorkflow,
    Workflow,
    load_workflow,
    resolve_workflow,
)
from src.engine.state import MAIN_LANE, EngineState, Lane
from src.harness.exec_service import check_model_and_effort, ready_agent
from src.harness.run_folder import RunFolder, new_run_id
from src.store.runs import Run, WorkflowRunInfo
from src.store.store import Store
from src.utils.clock import utc_now
from src.utils.errors import UserError, unknown_agent
from src.workspace.git import GitError
from src.workspace.manager import RepoState, Workspace

WarningCallback = Callable[[str], None]
_TRUE = {"true", "yes", "1", "on"}
_FALSE = {"false", "no", "0", "off"}


@dataclass(frozen=True, slots=True)
class PreparedRun:
    """A workflow that passed every check and is ready to start."""

    loaded: LoadedWorkflow
    workflow: Workflow
    """The workflow with ``{{ inputs.NAME }}`` agents, models and efforts filled in."""
    inputs: dict[str, Any]
    statuses: dict[str, AgentStatus]
    repo: RepoState


@dataclass(frozen=True, slots=True)
class RunOutcome:
    """How a workflow run (or resume) ended."""

    run_id: str
    status: EngineStatus
    error: str | None
    branch: str
    worktree: Path
    run_dir: Path
    diff_stat: str


def parse_inputs(specs: Mapping[str, InputSpec], given: Mapping[str, str]) -> dict[str, Any]:
    """Convert ``key=value`` strings to typed inputs, applying defaults.

    Raises
    ------
    UserError
        For unknown, missing or malformed inputs.
    """
    unknown = sorted(set(given) - set(specs))
    if unknown:
        raise UserError(
            f"unknown input(s): {', '.join(unknown)}; expected: {', '.join(specs) or 'none'}"
        )
    values: dict[str, Any] = {}
    for name, spec in specs.items():
        if name not in given:
            if spec.default is not None:
                values[name] = spec.default
            elif spec.required:
                raise UserError(f'missing input "{name}" (pass it with -i {name}=...)')
            continue
        raw = given[name]
        if spec.type == "number":
            try:
                values[name] = int(raw) if raw.lstrip("-").isdigit() else float(raw)
            except ValueError as error:
                raise UserError(f'input "{name}" must be a number, got "{raw}"') from error
        elif spec.type == "boolean":
            if raw.lower() not in _TRUE | _FALSE:
                raise UserError(f'input "{name}" must be true or false, got "{raw}"')
            values[name] = raw.lower() in _TRUE
        else:
            values[name] = raw
    return values


def _agent_nodes(workflow: Workflow) -> list[tuple[str, AgentNode]]:
    return [(i, n) for i, n in workflow.nodes.items() if isinstance(n, AgentNode)]


def _needs_resume(workflow: Workflow) -> set[str]:
    """Agents whose sessions must continue across prompts (shared or looped sessions)."""
    counts: dict[str, int] = {}
    for _, node in _agent_nodes(workflow):
        if node.session:
            counts[node.session] = counts.get(node.session, 0) + 1
    in_loop = {e.to for e in workflow.edges if e.loop} | {e.from_ for e in workflow.edges if e.loop}
    agents = set()
    for node_id, node in _agent_nodes(workflow):
        if node.session and (counts[node.session] > 1 or node_id in in_loop):
            agents.add(node.agent or workflow.defaults.agent or "")
    return agents - {""}


def _pid_is_openagent(pid: int | None) -> bool:
    if pid is None:
        return False
    try:
        return any("openagent" in part for part in psutil.Process(pid).cmdline())
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False


class RunService:
    """Starts and manages workflow runs."""

    def __init__(
        self,
        registry: AdapterRegistry,
        discovery: DiscoveryService,
        store: Store,
        paths: Paths,
        settings: Settings,
        workspace: Workspace,
        env: Mapping[str, str],
        new_id: Callable[[], str] = new_run_id,
    ) -> None:
        self._registry = registry
        self._discovery = discovery
        self._store = store
        self._paths = paths
        self._settings = settings
        self._workspace = workspace
        self._env = env
        self._new_id = new_id

    async def check_agents(
        self, workflow: Workflow, warn: WarningCallback | None
    ) -> dict[str, AgentStatus]:
        """Check every agent, model and effort the workflow uses.

        Raises
        ------
        UserError
            With the first problem found.
        """
        statuses: dict[str, AgentStatus] = {}
        for node_id, node in _agent_nodes(workflow):
            agent_id = node.agent or workflow.defaults.agent or ""
            level = (
                node.permissions or workflow.defaults.permissions or self._settings.run.permissions
            )
            if level.value == "read" and "replace_line" in node.tools:
                raise UserError(f'node "{node_id}": replace_line requires edit permission')
            adapter = self._registry.get(agent_id)
            if adapter is None:
                error = unknown_agent(agent_id, list(self._registry))
                raise UserError(f'node "{node_id}": {error}')
            if agent_id not in statuses:
                statuses[agent_id] = await ready_agent(self._discovery, adapter, warn)
            try:
                check_model_and_effort(
                    statuses[agent_id],
                    node.model or workflow.defaults.model,
                    node.effort or workflow.defaults.effort,
                    warn,
                )
            except UserError as error:
                raise UserError(f'node "{node_id}": {error}') from error
        agent_memory = self._settings.harness.memory == "agent"
        for agent_id in _needs_resume(workflow) if agent_memory else ():
            caps = statuses[agent_id].capabilities
            if caps is not None and not caps.session_resume:
                raise UserError(
                    f"{statuses[agent_id].display_name} cannot continue sessions, "
                    "but the workflow reuses one"
                )
        return statuses

    async def prepare(
        self, path: Path, given: Mapping[str, str], cwd: Path, warn: WarningCallback | None
    ) -> PreparedRun:
        """Validate the workflow, inputs, agents and repository; create nothing.

        Raises
        ------
        UserError
            For anything that would stop the run from starting.
        """
        loaded = load_workflow(path)
        inputs = parse_inputs(loaded.workflow.inputs, given)
        workflow = resolve_workflow(loaded.workflow, inputs)
        try:
            repo = await self._workspace.inspect(cwd)
        except GitError as error:
            raise UserError(
                f"{error} (workflow runs work in a git worktree of your repository)"
            ) from error
        statuses = await self.check_agents(workflow, warn)
        if repo.dirty and warn:
            warn(
                f"uncommitted changes in {repo.root} are not part of the run; "
                f"it starts from {repo.head[:12]}"
            )
        return PreparedRun(loaded, workflow, inputs, statuses, repo)

    def _context(
        self,
        run_id: str,
        workflow: Workflow,
        inputs: Mapping[str, Any],
        folder: RunFolder,
        statuses: Mapping[str, AgentStatus],
        repo: Path,
        branch: str,
        base: str,
        human: HumanIO,
        emit: Emit,
    ) -> EngineContext:
        return EngineContext(
            run_id=run_id,
            workflow=workflow,
            inputs=inputs,
            folder=folder,
            store=self._store,
            registry=self._registry,
            statuses=statuses,
            settings=self._settings.run,
            harness=self._settings.harness,
            kill_grace=self._settings.processes.kill_grace,
            workspace=self._workspace,
            repo=repo,
            branch=branch,
            base=base,
            human=human,
            emit=emit,
            env=self._env,
        )

    async def start(
        self, prepared: PreparedRun, *, human: HumanIO, emit: Emit, stop: asyncio.Event
    ) -> RunOutcome:
        """Create the run (folder, branch, worktree, rows) and execute it."""
        workflow = prepared.workflow
        run_id = self._new_id()
        folder = RunFolder.create(self._paths.runs_dir, run_id)
        branch = f"{self._settings.run.branch_prefix}{run_id}"
        try:
            await self._workspace.create_worktree(
                prepared.repo.root, branch, folder.worktree_path, prepared.repo.head
            )
        except GitError as error:
            raise UserError(f"could not create the run worktree: {error}") from error
        info = WorkflowRunInfo(
            workflow=workflow.name,
            workflow_path=str(prepared.loaded.path),
            workflow_hash=prepared.loaded.digest,
            repo=str(prepared.repo.root),
            base_branch=prepared.repo.branch,
            base_commit=prepared.repo.head,
            branch=branch,
            worktree=str(folder.worktree_path),
        )
        self._store.runs.create(
            run_id,
            {"workflow": workflow.name, "inputs": prepared.inputs},
            str(prepared.repo.root),
            utc_now(),
            workflow=info,
            pid=os.getpid(),
        )
        state = EngineState(
            lanes={MAIN_LANE: Lane(MAIN_LANE, branch, str(folder.worktree_path), None)}
        )
        folder.log_event(
            None,
            {
                "type": "run_started",
                "workflow": workflow.name,
                "inputs": prepared.inputs,
                "branch": branch,
            },
        )
        context = self._context(
            run_id,
            workflow,
            prepared.inputs,
            folder,
            prepared.statuses,
            prepared.repo.root,
            branch,
            prepared.repo.head,
            human,
            emit,
        )
        return await self._execute(context, state, stop)

    async def _execute(
        self, ctx: EngineContext, state: EngineState, stop: asyncio.Event
    ) -> RunOutcome:
        engine = Engine(ctx, state)
        try:
            result = await engine.run(stop)
        except BaseException as error:
            interrupted = isinstance(error, asyncio.CancelledError | KeyboardInterrupt)
            self._finish(
                ctx,
                EngineResult(
                    "cancelled" if interrupted else "failed",
                    "interrupted" if interrupted else f"internal error: {error!r}",
                ),
            )
            raise
        self._finish(ctx, result)
        diff = await self._workspace.diff_stat(ctx.repo, ctx.base, ctx.branch)
        return RunOutcome(
            ctx.run_id,
            result.status,
            result.error,
            ctx.branch,
            Path(state.lanes[MAIN_LANE].path),
            ctx.folder.root,
            diff,
        )

    def _finish(self, ctx: EngineContext, result: EngineResult) -> None:
        if result.status == "waiting":
            self._store.runs.set_waiting(ctx.run_id)
        else:
            self._store.runs.finish(ctx.run_id, result.status, utc_now(), result.error)
        ctx.folder.log_event(
            None, {"type": "run_finished", "status": result.status, "error": result.error}
        )

    def get_workflow_run(self, run_id: str) -> Run:
        """Return a workflow run.

        Raises
        ------
        UserError
            If there is no such workflow run.
        """
        run = self._store.runs.get(run_id)
        if run is None:
            raise UserError(f'no run "{run_id}"')
        if run.kind != "workflow":
            raise UserError(f"run {run_id} is a single-node exec run, not a workflow run")
        return run

    def _mark_stale(self, run: Run) -> Run:
        """Mark a run whose process is gone as cancelled."""
        if run.status == "running" and not _pid_is_openagent(run.pid):
            self._store.runs.finish(
                run.id, "cancelled", utc_now(), "the openagent process stopped unexpectedly"
            )
            refreshed = self._store.runs.get(run.id)
            return refreshed or run
        return run

    async def resume(
        self,
        run_id: str,
        *,
        human: HumanIO,
        emit: Emit,
        stop: asyncio.Event,
        warn: WarningCallback | None,
    ) -> RunOutcome:
        """Continue a cancelled, failed or waiting run from its last checkpoint.

        Raises
        ------
        UserError
            If the run cannot be resumed.
        """
        run = self._mark_stale(self.get_workflow_run(run_id))
        if run.discarded_at:
            raise UserError(f"run {run_id} was discarded")
        if run.status == "running":
            raise UserError(f"run {run_id} is still running (process {run.pid})")
        if run.status == "succeeded":
            raise UserError(
                f"run {run_id} already succeeded; merge it with: openagent merge {run_id}"
            )
        if run.state is None or not run.workflow_path or not run.repo or not run.branch:
            raise UserError(f"run {run_id} has no saved state to resume from")
        loaded = load_workflow(Path(run.workflow_path))
        if loaded.digest != run.workflow_hash and warn:
            warn(
                f"{run.workflow_path} changed since the run started; "
                "continuing with the current version"
            )
        inputs = run.input.get("inputs", {}) if isinstance(run.input, dict) else {}
        workflow = resolve_workflow(loaded.workflow, inputs)
        state = EngineState.from_dict(run.state)
        missing = [
            lane.path
            for lane in state.lanes.values()
            if not lane.merged and not Path(lane.path).is_dir()
        ]
        if missing:
            raise UserError(f"worktree missing: {missing[0]}")
        statuses = await self.check_agents(workflow, warn)
        state.requeue_for_resume()
        folder = RunFolder.open(self._paths.runs_dir, run_id)
        self._store.runs.set_running(run_id, os.getpid())
        self._store.runs.set_workflow_file(run_id, str(loaded.path), loaded.digest)
        folder.log_event(None, {"type": "run_resumed"})
        base = run.base_commit or run.branch
        context = self._context(
            run_id,
            workflow,
            inputs,
            folder,
            statuses,
            Path(run.repo),
            run.branch,
            base,
            human,
            emit,
        )
        return await self._execute(context, state, stop)

    def cancel(self, run_id: str) -> str:
        """Ask a running run to stop (like Ctrl+C in its terminal).

        Raises
        ------
        UserError
            If the run is not running.
        """
        run = self._store.runs.get(run_id)
        if run is None:
            raise UserError(f'no run "{run_id}"')
        if run.status != "running":
            raise UserError(f"run {run_id} is not running ({run.status})")
        if not _pid_is_openagent(run.pid) or run.pid is None:
            self._mark_stale(run)
            return (
                f"run {run_id} had no live process; marked cancelled "
                f"(resume with: openagent resume {run_id})"
            )
        os.kill(run.pid, signal.SIGINT)
        return f"asked process {run.pid} to stop run {run_id}"

    async def merge(self, run_id: str) -> str:
        """Merge a finished run's branch into the branch it started from.

        Raises
        ------
        UserError
            If the run cannot be merged.
        """
        run = self._mark_stale(self.get_workflow_run(run_id))
        if run.discarded_at:
            raise UserError(f"run {run_id} was discarded")
        if run.merged_at:
            raise UserError(f"run {run_id} was already merged at {run.merged_at}")
        if run.status != "succeeded":
            raise UserError(f"run {run_id} has not succeeded ({run.status}); resume it first")
        if not run.repo or not run.branch:
            raise UserError(f"run {run_id} has no branch")
        result = await self._workspace.merge_into(
            Path(run.repo),
            run.branch,
            run.base_branch,
            f"Merge openagent run {run_id} ({run.workflow})",
        )
        if not result.ok:
            raise UserError(f"merge refused: {result.detail}")
        self._store.runs.mark_merged(run_id, utc_now())
        return f"merged {run.branch} into {run.base_branch or 'HEAD'} in {run.repo}"

    async def discard(self, run_id: str) -> str:
        """Remove a run's worktrees and delete its branches. Logs are kept.

        Raises
        ------
        UserError
            If the run is still running.
        """
        run = self._mark_stale(self.get_workflow_run(run_id))
        if run.status == "running":
            raise UserError(f"run {run_id} is still running; cancel it first")
        if run.discarded_at:
            raise UserError(f"run {run_id} was already discarded")
        if not run.repo or not run.branch:
            raise UserError(f"run {run_id} has no branch")
        repo = Path(run.repo)
        state = EngineState.from_dict(run.state) if run.state else None
        lanes = (
            list(state.lanes.values())
            if state
            else [Lane(MAIN_LANE, run.branch, run.worktree or "", None)]
        )
        for lane in lanes:
            if lane.path:
                await self._workspace.remove_worktree(repo, Path(lane.path))
            await self._workspace.delete_branch(repo, lane.branch)
        self._store.runs.mark_discarded(run_id, utc_now())
        return f"removed {len(lanes)} worktree(s) and branch(es) of run {run_id}"
